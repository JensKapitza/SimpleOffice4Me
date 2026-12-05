package de.simpleoffice4me.android;

import android.media.MediaCodecList;
import android.media.MediaFormat;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** Coordinates native Android sender/receiver sessions and safe UI status. */
final class AndroidAudioStreamer {
    private static final int MAX_TARGETS = 16;
    private final Object lock = new Object();
    private AndroidAudioSender sender;
    private AndroidAudioReceiver receiver;

    static boolean opusEncoderAvailable() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return false;
        try {
            MediaFormat format = MediaFormat.createAudioFormat(
                    MediaFormat.MIMETYPE_AUDIO_OPUS,
                    AndroidAudioSender.SAMPLE_RATE,
                    AndroidAudioSender.CHANNELS);
            format.setInteger(MediaFormat.KEY_BIT_RATE, 64000);
            return new MediaCodecList(MediaCodecList.ALL_CODECS).findEncoderForFormat(format) != null;
        } catch (RuntimeException error) {
            return false;
        }
    }

    static boolean hasValidTargets(String destinationsJson) {
        try {
            parseTargets(destinationsJson);
            return true;
        } catch (Exception invalid) {
            return false;
        }
    }

    static String senderHint(String outcome) {
        return switch (outcome) {
            case "ok" -> "";
            case "invalid-target" -> "Gib zuerst die Adresse des Empfängers mit Port ein, zum Beispiel 192.168.1.50:5004.";
            case "unsupported" -> "Dieses Gerät stellt keinen passenden Opus-Encoder bereit.";
            default -> "Android-Audiosender konnte nicht gestartet werden.";
        };
    }

    String startSender(String destinationsJson, int bitrateKbps) {
        if (!opusEncoderAvailable()) return "unsupported";
        final List<AndroidAudioSender.Target> targets;
        try {
            targets = parseTargets(destinationsJson);
        } catch (Exception error) {
            return "invalid-target";
        }
        synchronized (lock) {
            stopSenderLocked();
            sender = new AndroidAudioSender(targets, bitrateKbps);
            sender.start();
        }
        return "ok";
    }

    String startReceiver(int port) {
        if (port < 1024 || port > 65535) return "invalid-port";
        synchronized (lock) {
            stopReceiverLocked();
            receiver = new AndroidAudioReceiver(port);
            receiver.start();
        }
        return "ok";
    }

    void stopSender() {
        synchronized (lock) {
            stopSenderLocked();
        }
    }

    void stopReceiver() {
        synchronized (lock) {
            stopReceiverLocked();
        }
    }

    void stopAll() {
        synchronized (lock) {
            stopSenderLocked();
            stopReceiverLocked();
        }
    }

    boolean manualModeActive() {
        synchronized (lock) {
            return (sender != null && sender.isRunning()) || (receiver != null && receiver.isRunning());
        }
    }

    String statusJson(boolean includeProtectedReceiver) {
        synchronized (lock) {
            try {
                JSONObject result = new JSONObject();
                result.put("platform", "android");
                if (includeProtectedReceiver) {
                    result.put("protected_receiver_armed", AndroidBroadcastReceiveService.activeLocally());
                }
                result.put("opus_encoder", opusEncoderAvailable());
                result.put("last_error", currentError());
                result.put("local_ipv4", AndroidLanNetwork.localIpv4Addresses());
                result.put("sender", sender != null && sender.isRunning()
                        ? new JSONObject()
                                .put("running", true)
                                .put("ready", sender.isReady())
                                .put("source", "Android Systemmikrofon")
                                .put("backend", "android")
                        : JSONObject.NULL);
                result.put("receiver", receiver != null && receiver.isRunning()
                        ? new JSONObject()
                                .put("running", true)
                                .put("ready", receiver.isReady())
                                .put("receiving", receiver.isReceiving())
                                .put("decoding", receiver.isDecoding())
                                .put("output", receiver.hasOutput())
                                .put("output_route", receiver.outputRoute())
                                .put("port", receiver.port())
                                .put("speaker_devices", new JSONArray().put("Android Systemausgabe"))
                                .put("virtual_microphone", "")
                        : JSONObject.NULL);
                return result.toString();
            } catch (Exception error) {
                return "{\"platform\":\"android\",\"last_error\":\"Status konnte nicht gelesen werden.\"}";
            }
        }
    }

    private String currentError() {
        if (sender != null && !sender.error().isEmpty()) return sender.error();
        if (receiver != null && !receiver.error().isEmpty()) return receiver.error();
        return "";
    }

    private void stopSenderLocked() {
        if (sender != null) sender.stop();
        sender = null;
    }

    private void stopReceiverLocked() {
        if (receiver != null) receiver.stop();
        receiver = null;
    }

    private static List<AndroidAudioSender.Target> parseTargets(String json) throws Exception {
        if (json == null || json.length() > 8192) throw new IllegalArgumentException("targets");
        JSONArray array = new JSONArray(json);
        if (array.length() < 1 || array.length() > MAX_TARGETS) {
            throw new IllegalArgumentException("targets");
        }
        List<AndroidAudioSender.Target> result = new ArrayList<>();
        for (int index = 0; index < array.length(); index++) {
            JSONObject item = array.getJSONObject(index);
            String host = item.optString("host", "").trim();
            int port = item.optInt("port", 5004);
            if (host.isEmpty() || host.length() > 253 || port < 1024 || port > 65535) {
                throw new IllegalArgumentException("target");
            }
            result.add(new AndroidAudioSender.Target(host, port));
        }
        return result;
    }
}
