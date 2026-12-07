package de.simpleoffice4me.android;

import android.content.ContentResolver;
import android.content.Context;
import android.content.ContextWrapper;
import android.net.Uri;
import android.provider.DocumentsContract;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Objects;

/** Android ContentResolver → real SQLite inventory → multipart preparation. */
final class FolderImportSafAcceptance {
    private FolderImportSafAcceptance() {}

    static void verify(Context target) throws ReflectiveOperationException {
        Method collect = AndroidFolderImportTask.class.getDeclaredMethod("collectFiles");
        collect.setAccessible(true);
        // The native API wraps a local fixture; no exported provider, package
        // visibility override or persisted grant is introduced for testing.
        ContentResolver resolver = ContentResolver.wrap(new FolderImportFixtureProvider());
        Context fixture = new ContextWrapper(target) {
            @Override public Context getApplicationContext() {
                return this;
            }

            @Override public ContentResolver getContentResolver() {
                return resolver;
            }
        };
        AndroidFolderImportTask task = task(fixture, FolderImportFixtureProvider.CURRENT_TREE);
        try (AndroidFolderImportInventory inventory = (AndroidFolderImportInventory) collect.invoke(task)) {
            check(inventory.size() == 5, "unexpected file count");
            check("a-epoch.txt".equals(inventory.get(0).fileName()), "unstable inventory sorting");
            check(Objects.equals(0L, inventory.get(0).sourceModifiedMs), "epoch was not preserved");
            check(Objects.equals(FolderImportFixtureProvider.FILE_TIME, inventory.get(1).sourceModifiedMs),
                    "known time was not preserved");
            List<AndroidFolderImportInventory.Entry> tail = inventory.readRange(inventory.get(1).sortKey, 10);
            check(tail.size() == 3 && tail.stream().allMatch(row -> row.sourceModifiedMs == null),
                    "optional or invalid values leaked into the inventory");
            checkMultipart(task, inventory.readRange("", 10),
                    "[0," + FolderImportFixtureProvider.FILE_TIME + ",null,null,null]");
        }
        AndroidFolderImportTask legacy = task(fixture, FolderImportFixtureProvider.LEGACY_TREE);
        try (AndroidFolderImportInventory inventory = (AndroidFolderImportInventory) collect.invoke(legacy)) {
            check(inventory.size() == 1 && inventory.get(0).sourceModifiedMs == null,
                    "legacy provider fallback did not preserve an unknown timestamp");
            checkMultipart(legacy, inventory.readRange("", 10), "[null]");
        }
    }

    private static AndroidFolderImportTask task(Context target, String root) {
        Uri uri = DocumentsContract.buildTreeDocumentUri(FolderImportFixtureProvider.AUTHORITY, root);
        return new AndroidFolderImportTask(target, List.of(uri), List.of(), "", "",
                1024 * 1024L, null);
    }

    private static void checkMultipart(AndroidFolderImportTask task, List<AndroidFolderImportInventory.Entry> files,
            String expected) throws ReflectiveOperationException {
        Method prepare = AndroidFolderImportTask.class.getDeclaredMethod("prepareUpload", List.class, String.class);
        prepare.setAccessible(true);
        Object upload = prepare.invoke(task, files, "1234567890abcdef1234567890abcdef");
        Field field = upload.getClass().getDeclaredField("modifiedField");
        field.setAccessible(true);
        String part = new String((byte[]) field.get(upload), StandardCharsets.UTF_8);
        String separator = "\r\n\r\n";
        int dataStart = part.indexOf(separator);
        check(dataStart >= 0 && part.substring(0, dataStart).contains("name=\"source_modified_ms\"")
                        && part.substring(dataStart + separator.length()).equals(expected + "\r\n"),
                "unexpected timestamp multipart part");
    }

    private static void check(boolean condition, String reason) {
        if (!condition) throw new AssertionError(reason);
    }
}
