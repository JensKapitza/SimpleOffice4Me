package de.simpleoffice4me.android;

import java.util.List;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.function.BooleanSupplier;

/** One explicitly held-to-talk Android microphone feeding multiple authenticated destinations. */
final class AndroidBroadcastCapture {
    private AndroidBroadcastCapture() {}

    // Called on a capture worker after local opt-in and Android microphone permission.
    static void send(List<AndroidBroadcastFanout.Target> trustedTargets, int bitrateKbps,
                     BooleanSupplier pressed, Runnable recordingStarted) throws Exception {
        if (!pressed.getAsBoolean()) return;
        var deadlines = new ScheduledThreadPoolExecutor(2, task -> new Thread(task, "audio-send-deadline"));
        deadlines.setRemoveOnCancelPolicy(true);
        try (var transport = new AndroidBroadcastFanout(trustedTargets, deadlines)) {
            AndroidMicrophoneOpus.run(Math.max(16, Math.min(bitrateKbps, 256)), pressed,
                    recordingStarted, (opus, timestampUs) -> pressed.getAsBoolean() && transport.offer(opus));
        } finally {
            // Let already queued stand-alone socket closures run after release.
            deadlines.shutdown();
        }
    }
}
