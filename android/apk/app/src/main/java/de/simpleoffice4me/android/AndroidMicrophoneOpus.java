package de.simpleoffice4me.android;

import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaCodec;
import android.media.MediaFormat;
import android.media.MediaRecorder;

import java.nio.ByteBuffer;
import java.util.function.BooleanSupplier;

/** One Android microphone/Opus path for both manual RTP and authenticated audio. */
final class AndroidMicrophoneOpus {
    static final int SAMPLE_RATE = 48000;
    static final int CHANNELS = 2;
    private static final int FRAME_SAMPLES = 960;
    private static final int MONO_FRAME_BYTES = FRAME_SAMPLES * 2;
    private static final int STEREO_FRAME_BYTES = FRAME_SAMPLES * CHANNELS * 2;

    interface Output {
        // False ends capture. The transport must not keep recording with no recipients.
        boolean offer(byte[] opus, long presentationTimeUs) throws Exception;
    }

    static final class CaptureFailure extends Exception {
        CaptureFailure(String message, Exception cause) { super(message, cause); }
    }

    private AndroidMicrophoneOpus() {}

    static void run(int bitrateKbps, BooleanSupplier running, Runnable ready, Output output) throws Exception {
        AudioRecord recorder = null;
        MediaCodec encoder = null;
        String stage = "Das Android-Mikrofon konnte nicht geöffnet werden. Prüfe Mikrofonzugriff und andere aktive Apps.";
        boolean streaming = false;
        try {
            if (!running.getAsBoolean()) return;
            recorder = createRecorder();
            stage = "Der Android-Opus-Encoder konnte nicht starten.";
            encoder = createEncoder(bitrateKbps);
            if (!running.getAsBoolean()) return;
            stage = "Das Android-Mikrofon liefert keine Aufnahme. Prüfe Mikrofonzugriff und andere aktive Apps.";
            recorder.startRecording();
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) {
                throw new IllegalStateException("audio-record-not-recording");
            }
            streaming = true;
            ready.run();
            stream(recorder, encoder, running, output);
        } catch (SecurityException denied) {
            throw denied;
        } catch (Exception failure) {
            if (streaming) throw failure;
            throw new CaptureFailure(stage, failure);
        } finally {
            try {
                if (recorder != null) {
                    try { recorder.stop(); } catch (IllegalStateException ignored) { }
                    recorder.release();
                }
            } finally {
                stopCodec(encoder);
            }
        }
    }

    private static void stream(AudioRecord recorder, MediaCodec encoder, BooleanSupplier running,
                               Output output) throws Exception {
        byte[] mono = new byte[MONO_FRAME_BYTES];
        long samplesSubmitted = 0;
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        while (running.getAsBoolean() && !Thread.currentThread().isInterrupted()) {
            int read = recorder.read(mono, 0, mono.length, AudioRecord.READ_BLOCKING);
            if (!running.getAsBoolean() || Thread.currentThread().isInterrupted()) return;
            if (read < 0) throw new IllegalStateException("audio-record-read");
            if (read <= 1) continue;
            samplesSubmitted = queuePcm(encoder, mono, read - read % 2, samplesSubmitted);
            int index;
            while (running.getAsBoolean() && (index = encoder.dequeueOutputBuffer(info, 0)) >= 0) {
                try {
                    if ((info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0 || info.size <= 0) continue;
                    ByteBuffer buffer = encoder.getOutputBuffer(index);
                    if (buffer == null) continue;
                    byte[] opus = new byte[info.size];
                    buffer.position(info.offset);
                    buffer.limit(info.offset + info.size);
                    buffer.get(opus);
                    if (!running.getAsBoolean() || !output.offer(opus, info.presentationTimeUs)) return;
                } finally {
                    encoder.releaseOutputBuffer(index, false);
                }
            }
        }
    }

    private static AudioRecord createRecorder() {
        int minBuffer = AudioRecord.getMinBufferSize(
                SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        if (minBuffer <= 0) throw new IllegalStateException("audio-record-buffer");
        AudioRecord recorder = new AudioRecord(
                MediaRecorder.AudioSource.MIC,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                Math.max(minBuffer, MONO_FRAME_BYTES * 4));
        if (recorder.getState() != AudioRecord.STATE_INITIALIZED) {
            recorder.release();
            throw new IllegalStateException("audio-record-init");
        }
        return recorder;
    }

    private static MediaCodec createEncoder(int bitrateKbps) throws Exception {
        MediaFormat format = MediaFormat.createAudioFormat(
                MediaFormat.MIMETYPE_AUDIO_OPUS, SAMPLE_RATE, CHANNELS);
        format.setInteger(MediaFormat.KEY_BIT_RATE, bitrateKbps * 1000);
        format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, STEREO_FRAME_BYTES);
        MediaCodec encoder = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS);
        try {
            encoder.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            encoder.start();
            return encoder;
        } catch (RuntimeException error) {
            encoder.release();
            throw error;
        }
    }

    private static long queuePcm(MediaCodec encoder, byte[] mono, int read, long samplesSubmitted) {
        int inputIndex = encoder.dequeueInputBuffer(10000);
        if (inputIndex < 0) return samplesSubmitted;
        ByteBuffer input = encoder.getInputBuffer(inputIndex);
        if (input == null) {
            encoder.queueInputBuffer(inputIndex, 0, 0, 0, 0);
            return samplesSubmitted;
        }
        input.clear();
        for (int offset = 0; offset < read; offset += 2) {
            input.put(mono[offset]).put(mono[offset + 1]);
            input.put(mono[offset]).put(mono[offset + 1]);
        }
        long ptsUs = samplesSubmitted * 1_000_000L / SAMPLE_RATE;
        int monoSamples = read / 2;
        encoder.queueInputBuffer(inputIndex, 0, monoSamples * 4, ptsUs, 0);
        return samplesSubmitted + monoSamples;
    }

    private static void stopCodec(MediaCodec codec) {
        if (codec == null) return;
        try { codec.stop(); } catch (IllegalStateException ignored) { }
        codec.release();
    }
}
