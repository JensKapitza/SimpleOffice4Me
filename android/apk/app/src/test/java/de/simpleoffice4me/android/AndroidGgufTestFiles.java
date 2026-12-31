// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.util.function.BooleanSupplier;

/** JVM filesystem equivalent of the Android Os.link publication primitive. */
final class AndroidGgufTestFiles {
    private AndroidGgufTestFiles() { }

    static void publish(File partial, File destination) throws IOException {
        Files.createLink(destination.toPath(), partial.toPath());
    }

    static AndroidGgufModelStore.Result stage(InputStream source, File root, long maximumBytes,
                                              long availableBytes, long reserveBytes,
                                              BooleanSupplier canceled) throws IOException {
        return AndroidGgufModelStore.stage(source, root, maximumBytes, availableBytes, reserveBytes,
                canceled, AndroidGgufTestFiles::publish);
    }
}
