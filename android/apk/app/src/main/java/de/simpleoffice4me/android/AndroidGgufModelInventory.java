// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import java.io.File;
import java.io.IOException;
import java.io.InterruptedIOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.regex.Pattern;
import java.util.function.BooleanSupplier;

/** Inventory and explicit removal of staged files; no claim of model integrity or runtime readiness. */
final class AndroidGgufModelInventory {
    private static final Pattern NAME = Pattern.compile("[0-9a-f]{64}\\.gguf");

    static final class Candidate {
        final String modelId;
        final long sizeBytes;

        private Candidate(String modelId, long sizeBytes) {
            this.modelId = modelId;
            this.sizeBytes = sizeBytes;
        }
    }

    private AndroidGgufModelInventory() { }

    /**
     * Reads only a dedicated app-private model directory. Results are ordered by identity.
     * The filename is an unverified claimed identity: openVerified is still required before use.
     * A missing directory is an empty inventory, not an instruction to create it.
     */
    static List<Candidate> listStored(File privateDirectory, long maximumBytes) throws IOException {
        return listStored(privateDirectory, maximumBytes, () -> false);
    }

    static List<Candidate> listStored(File privateDirectory, long maximumBytes, BooleanSupplier canceled)
            throws IOException {
        if (privateDirectory == null || maximumBytes < 24 || canceled == null) {
            throw new IllegalArgumentException("Invalid GGUF inventory parameters");
        }
        checkCanceled(canceled);
        File root = privateDirectory.getCanonicalFile();
        if (!privateDirectory.getAbsoluteFile().equals(root)) {
            throw new IOException("Private model directory is invalid");
        }
        if (!root.exists()) {
            checkCanceled(canceled);
            return Collections.emptyList();
        }
        if (!root.isDirectory()) throw new IOException("Private model directory is unavailable");
        String[] names = root.list();
        checkCanceled(canceled);
        if (names == null) throw new IOException("Private model directory could not be listed");
        if (names.length > AndroidGgufPartialImports.MAX_DIRECTORY_ENTRIES) {
            throw new IOException("Private model directory contains too many entries");
        }
        Arrays.sort(names);
        List<Candidate> candidates = new ArrayList<>();
        for (String name : names) {
            checkCanceled(canceled);
            if (!NAME.matcher(name).matches()) continue;
            File file = new File(root, name);
            if (!file.isFile() || !file.getCanonicalFile().equals(file)) continue;
            long size = file.length();
            if (size < 24 || size > maximumBytes) continue;
            candidates.add(new Candidate(name.substring(0, 64), size));
        }
        checkCanceled(canceled);
        return Collections.unmodifiableList(candidates);
    }

    private static void checkCanceled(BooleanSupplier canceled) throws InterruptedIOException {
        if (canceled.getAsBoolean()) throw new InterruptedIOException("GGUF inventory canceled");
    }

    /** Remove only the confirmed private candidate, never the source document or a partial import. */
    static boolean removeStored(File privateDirectory, Candidate candidate, BooleanSupplier canceled)
            throws IOException {
        if (privateDirectory == null || candidate == null || canceled == null) {
            throw new IllegalArgumentException("Invalid GGUF removal parameters");
        }
        if (canceled.getAsBoolean()) return false;
        File root = privateDirectory.getCanonicalFile();
        File model = new File(root, candidate.modelId + ".gguf");
        if (!root.isDirectory() || !privateDirectory.getAbsoluteFile().equals(root)
                || !model.isFile() || !model.getCanonicalFile().equals(model)
                || model.length() != candidate.sizeBytes) {
            throw new IOException("Stored model changed; refresh the inventory");
        }
        if (canceled.getAsBoolean()) return false;
        if (!model.delete()) throw new IOException("Stored model could not be removed");
        return true;
    }
}
