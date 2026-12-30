// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import java.io.File;
import java.io.IOException;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;

/** Recovery of private, unpublished import copies; all current writers run in the app process. */
final class AndroidGgufPartialImports {
    private static final Pattern NAME = Pattern.compile("import-(?:-?[0-9]{1,20}|[0-9a-f]{32})\\.part");
    private static final int MAX_DIRECTORY_ENTRIES = 4096;
    private static final Set<File> ACTIVE = new HashSet<>();

    private AndroidGgufPartialImports() { }

    static synchronized File create(File root) throws IOException {
        if (!root.isDirectory() || !root.getAbsoluteFile().equals(root.getCanonicalFile())) {
            throw new IOException("Private model directory is invalid");
        }
        File partial = new File(root, "import-" + UUID.randomUUID().toString().replace("-", "") + ".part");
        if (!partial.createNewFile()) throw new IOException("Private import file already exists");
        ACTIVE.add(partial.getAbsoluteFile());
        return partial;
    }

    static synchronized void release(File partial, boolean published) throws IOException {
        File path = partial.getAbsoluteFile();
        try {
            if (!published && path.exists() && !path.delete()) {
                throw new IOException("Could not remove incomplete model import");
            }
        } finally {
            ACTIVE.remove(path);
        }
    }

    /** Only the model manager calls this; do not call from another process or a read-only listing. */
    static synchronized void recoverAbandoned(File privateDirectory, BooleanSupplier canceled) throws IOException {
        if (privateDirectory == null || canceled == null) throw new IllegalArgumentException("Invalid recovery parameters");
        File root = privateDirectory.getCanonicalFile();
        if (!privateDirectory.getAbsoluteFile().equals(root)) throw new IOException("Private model directory is invalid");
        if (!root.exists()) return;
        if (!root.isDirectory()) throw new IOException("Private model directory is unavailable");
        String[] names = root.list();
        if (names == null || names.length > MAX_DIRECTORY_ENTRIES) {
            throw new IOException("Private model directory cannot be safely enumerated");
        }
        for (String name : names) {
            if (canceled.getAsBoolean()) return;
            if (!NAME.matcher(name).matches()) continue;
            File partial = new File(root, name);
            if (ACTIVE.contains(partial) || !partial.isFile() || !partial.getCanonicalFile().equals(partial)) continue;
            if (!partial.delete()) throw new IOException("Could not remove abandoned model import");
        }
    }
}
