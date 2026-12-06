package de.simpleoffice4me.android;

import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.media.MediaCodec;
import android.media.MediaFormat;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BooleanSupplier;

/** Android audio sink for the already-paired live receiver. It does not record or schedule media. */
final class AndroidBroadcastPlayback {
    private static final int RATE = 48_000;
    private static final int CHANNELS = 2;
    private static final int FRAME_BYTES = 960 * CHANNELS * Short.BYTES;
    private static final int MAX_DRAIN = 4;
    private static final AudioAttributes ATTRIBUTES = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build();

    private AndroidBroadcastPlayback() {}

    static AndroidBroadcastStream.Output open(Context context, BooleanSupplier receiverActive,
                                              Runnable endThisStream) throws IOException {
        return open(context, receiverActive, endThisStream, () -> {});
    }

    // Package-private observer for verifying actual native PCM writes in the disposable AVD.
    static AndroidBroadcastStream.Output open(Context context, BooleanSupplier receiverActive,
                                              Runnable endThisStream, Runnable pcmWritten) throws IOException {
        var manager = (AudioManager) context.getSystemService(Context.AUDIO_SERVICE);
        if (manager == null || !receiverActive.getAsBoolean()) throw new IOException("Audio output not available");
        var focusActive = new AtomicBoolean(true);
        var stopped = new AtomicBoolean(false);
        var playout = new AtomicReference<AndroidBroadcastPlayout>();
        AudioManager.OnAudioFocusChangeListener listener = change -> {
            if (change == AudioManager.AUDIOFOCUS_GAIN) return;
            if (focusActive.compareAndSet(true, false) && !stopped.get()) {
                try {
                    var current = playout.get();
                    if (current != null) current.close();
                } finally {
                    endThisStream.run();
                }
            }
        };
        Focus focus = acquire(manager, listener);
        if (focus == null) throw new IOException("Android audio focus is not available");
        MediaCodec codec = null;
        AudioTrack track = null;
        try {
            if (!focusActive.get() || !receiverActive.getAsBoolean()) throw new IOException("Audio authorization ended");
            codec = createDecoder();
            track = createTrack();
            if (!focusActive.get() || !receiverActive.getAsBoolean()) throw new IOException("Audio authorization ended");
            track.play();
            BooleanSupplier canPlay = () -> focusActive.get() && receiverActive.getAsBoolean();
            var active = new AndroidBroadcastPlayout(new Hardware(codec, track, focus, stopped, canPlay, pcmWritten),
                    canPlay, System::currentTimeMillis);
            playout.set(active);
            if (!canPlay.getAsBoolean()) active.close();
            return active;
        } catch (RuntimeException | IOException failure) {
            stopped.set(true);
            release(codec, track, focus);
            throw new IOException("Android broadcast output could not start", failure);
        }
    }

    private interface Focus { void release(); }

    @SuppressWarnings("deprecation") // Android 7 uses the legacy audio-focus API.
    private static Focus acquire(AudioManager manager, AudioManager.OnAudioFocusChangeListener changed) {
        if (Build.VERSION.SDK_INT >= 26) return Api26.acquire(manager, changed);
        return manager.requestAudioFocus(changed, AudioManager.STREAM_MUSIC,
                AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
                ? () -> manager.abandonAudioFocus(changed) : null;
    }

    private static final class Api26 {
        static Focus acquire(AudioManager manager, AudioManager.OnAudioFocusChangeListener changed) {
            AudioFocusRequest request = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                    .setAudioAttributes(ATTRIBUTES).setWillPauseWhenDucked(true).setAcceptsDelayedFocusGain(false)
                    .setOnAudioFocusChangeListener(changed, new Handler(Looper.getMainLooper())).build();
            return manager.requestAudioFocus(request) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
                    ? () -> manager.abandonAudioFocusRequest(request) : null;
        }
    }

    private static AudioTrack createTrack() {
        int min = AudioTrack.getMinBufferSize(RATE, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT);
        if (min <= 0) throw new IllegalStateException("Audio buffer unavailable");
        var track = new AudioTrack.Builder().setAudioAttributes(ATTRIBUTES).setAudioFormat(new AudioFormat.Builder()
                .setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO).build())
                .setBufferSizeInBytes(Math.max(min, FRAME_BYTES * 3)).setTransferMode(AudioTrack.MODE_STREAM).build();
        if (track.getState() == AudioTrack.STATE_INITIALIZED) return track;
        track.release();
        throw new IllegalStateException("Audio track is not initialized");
    }

    // Same 48 kHz stereo Opus setup as the existing manual receiver, without a UDP listener.
    private static MediaCodec createDecoder() throws IOException {
        var format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, RATE, CHANNELS);
        var head = ByteBuffer.allocate(19).order(ByteOrder.LITTLE_ENDIAN);
        head.put("OpusHead".getBytes(StandardCharsets.US_ASCII))
                .put((byte) 1).put((byte) CHANNELS).putShort((short) 0).putInt(RATE).putShort((short) 0).put((byte) 0);
        head.flip();
        format.setByteBuffer("csd-0", head);
        format.setByteBuffer("csd-1", nativeLong(0));
        format.setByteBuffer("csd-2", nativeLong(80_000_000L));
        var decoder = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS);
        try {
            decoder.configure(format, null, null, 0);
            decoder.start();
            return decoder;
        } catch (RuntimeException failed) {
            decoder.release();
            throw failed;
        }
    }

    private static ByteBuffer nativeLong(long value) {
        var buffer = ByteBuffer.allocate(Long.BYTES).order(ByteOrder.nativeOrder()).putLong(value);
        buffer.flip();
        return buffer;
    }

    private static final class Hardware implements AndroidBroadcastPlayout.Device {
        private final MediaCodec codec;
        private final AudioTrack track;
        private final Focus focus;
        private final AtomicBoolean stopped;
        private final BooleanSupplier canPlay;
        private final Runnable pcmWritten;
        private final MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();

        Hardware(MediaCodec codec, AudioTrack track, Focus focus, AtomicBoolean stopped,
                 BooleanSupplier canPlay, Runnable pcmWritten) {
            this.codec = codec;
            this.track = track;
            this.focus = focus;
            this.stopped = stopped;
            this.canPlay = canPlay;
            this.pcmWritten = pcmWritten;
        }

        @Override public void decodeAndWrite(byte[] opus, long ptsUs) {
            if (stopped.get() || !canPlay.getAsBoolean()) return;
            int index = codec.dequeueInputBuffer(0);
            if (index >= 0) {
                ByteBuffer input = codec.getInputBuffer(index);
                if (input == null || input.capacity() < opus.length) throw new IllegalStateException("Opus buffer invalid");
                input.clear();
                input.put(opus);
                codec.queueInputBuffer(index, 0, opus.length, ptsUs, 0);
            }
            // No per-sample blocking, no retry queue and therefore no playback after coming back online.
            for (int i = 0; i < MAX_DRAIN && !stopped.get() && canPlay.getAsBoolean(); i++) {
                int outputIndex = codec.dequeueOutputBuffer(info, 0);
                if (outputIndex == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    var format = codec.getOutputFormat();
                    if (format.getInteger(MediaFormat.KEY_SAMPLE_RATE) != RATE
                            || format.getInteger(MediaFormat.KEY_CHANNEL_COUNT) != CHANNELS)
                        throw new IllegalStateException("Unexpected broadcast audio format");
                    continue;
                }
                if (outputIndex < 0) return;
                try {
                    var pcm = codec.getOutputBuffer(outputIndex);
                    if (pcm == null || info.size <= 0 || info.size > FRAME_BYTES * 4
                            || (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0) continue;
                    pcm.position(info.offset);
                    pcm.limit(info.offset + info.size);
                    if (!canPlay.getAsBoolean()) return;
                    int written = track.write(pcm, info.size, AudioTrack.WRITE_NON_BLOCKING);
                    if (written < 0) throw new IllegalStateException("Audio device stopped accepting PCM");
                    if (written > 0) pcmWritten.run();
                } finally {
                    codec.releaseOutputBuffer(outputIndex, false);
                }
            }
        }

        @Override public void stopAndDiscard() {
            if (stopped.compareAndSet(false, true)) release(codec, track, focus);
        }
    }

    private static void release(MediaCodec codec, AudioTrack track, Focus focus) {
        try {
            if (track != null) {
                try { track.pause(); track.flush(); } catch (IllegalStateException unavailable) { /* Already detached. */ }
                track.release();
            }
        } finally {
            try {
                if (codec != null) {
                    try { codec.stop(); } catch (IllegalStateException unavailable) { /* Already detached. */ }
                    codec.release();
                }
            } finally {
                focus.release();
            }
        }
    }
}
