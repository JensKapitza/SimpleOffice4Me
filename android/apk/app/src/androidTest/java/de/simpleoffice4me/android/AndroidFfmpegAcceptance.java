package de.simpleoffice4me.android;

import android.content.Context;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import java.io.File;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;

/** Exercises the packaged command as the app UID, never as adb shell. */
final class AndroidFfmpegAcceptance {
    private AndroidFfmpegAcceptance() {}

    static void verify(Context target, Bundle result) throws Exception {
        result.putString("stage", "ffmpeg_app_uid_offline");
        int uid = android.os.Process.myUid();
        check(uid >= 10000 && uid == target.getApplicationInfo().uid);
        check(Build.VERSION.SDK_INT >= 29 && target.getApplicationInfo().targetSdkVersion >= 29);
        check(Settings.Global.getInt(target.getContentResolver(), Settings.Global.AIRPLANE_MODE_ON, 0) == 1);
        result.putString("stage", "ffmpeg_apk_native_dir");
        File directory = new File(target.getApplicationInfo().nativeLibraryDir).getCanonicalFile();
        File ffmpeg = entry(directory, "libffmpeg_tool.so");
        File ffprobe = entry(directory, "libffprobe_tool.so");
        Path fixture = Files.createTempDirectory(target.getCacheDir().toPath(), "ffmpeg-apk-");
        Path original = fixture.resolve("before.wav");
        Path converted = fixture.resolve("after.wav");
        Path log = fixture.resolve("process.log");
        try {
            int samples = 1000;
            ByteBuffer wav = ByteBuffer.allocate(44 + samples * 2).order(ByteOrder.LITTLE_ENDIAN);
            wav.put("RIFF".getBytes(StandardCharsets.US_ASCII)).putInt(36 + samples * 2);
            wav.put("WAVEfmt ".getBytes(StandardCharsets.US_ASCII)).putInt(16);
            wav.putShort((short) 1).putShort((short) 1).putInt(8000).putInt(16000);
            wav.putShort((short) 2).putShort((short) 16);
            wav.put("data".getBytes(StandardCharsets.US_ASCII)).putInt(samples * 2);
            for (int i = 0; i < samples; i++) wav.putShort((short) (i % 16 < 8 ? 4096 : -4096));
            Files.write(original, wav.array());
            result.putString("stage", "ffprobe_input");
            probe(ffprobe, fixture, original, log, 8000);
            result.putString("stage", "ffmpeg_audio_conversion");
            invoke(ffmpeg, fixture, log, "-nostdin", "-v", "error", "-i", original.toString(),
                    "-map", "0:a:0", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", converted.toString());
            check(Files.size(converted) > 4000 && Files.size(converted) < 4200);
            result.putString("stage", "ffprobe_output");
            probe(ffprobe, fixture, converted, log, 16000);
            result.remove("stage");
        } finally {
            Files.deleteIfExists(log);
            Files.deleteIfExists(converted);
            Files.deleteIfExists(original);
            Files.deleteIfExists(fixture);
        }
    }

    private static File entry(File directory, String name) throws Exception {
        File literal = new File(directory, name);
        File executable = literal.getCanonicalFile();
        check(executable.equals(literal) && executable.isFile() && executable.canExecute());
        return executable;
    }

    private static void probe(File binary, Path cwd, Path audio, Path log, int rate) throws Exception {
        invoke(binary, cwd, log, "-v", "error", "-select_streams", "a:0", "-show_entries",
                "stream=codec_name,sample_rate,channels", "-of", "json", audio.toString());
        check(Files.size(log) <= 8192);
        JSONObject output = new JSONObject(new String(Files.readAllBytes(log), StandardCharsets.UTF_8));
        var streams = output.getJSONArray("streams");
        check(streams.length() == 1);
        var stream = streams.getJSONObject(0);
        check("pcm_s16le".equals(stream.getString("codec_name")) && stream.getInt("sample_rate") == rate
                && stream.getInt("channels") == 1);
    }

    private static void invoke(File binary, Path cwd, Path log, String... arguments) throws Exception {
        ArrayList<String> command = new ArrayList<>();
        command.add(binary.getPath());
        Collections.addAll(command, arguments);
        ProcessBuilder builder = new ProcessBuilder(command).directory(cwd.toFile())
                .redirectErrorStream(true).redirectOutput(log.toFile());
        builder.environment().remove("LD_LIBRARY_PATH");
        builder.environment().remove("LD_PRELOAD");
        Process child = builder.start();
        try {
            child.getOutputStream().close();
            check(child.waitFor(20, TimeUnit.SECONDS) && child.exitValue() == 0);
        } finally {
            if (child.isAlive()) child.destroyForcibly();
        }
    }

    private static void check(boolean passed) {
        if (!passed) throw new AssertionError("apk_ffmpeg_acceptance_failed");
    }
}
