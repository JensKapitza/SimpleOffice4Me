package de.simpleoffice4me.android;

import java.nio.charset.StandardCharsets;
import java.text.Normalizer;
import java.util.Locale;
import java.util.regex.Pattern;

/** Preflight the same portable segment restrictions as the server upload route. */
final class FolderImportPortableName {
    private static final Pattern DEVICE = Pattern.compile(
            "(?:CON|PRN|AUX|NUL|CONIN\\$|CONOUT\\$|(?:COM|LPT)[1-9\u00b9\u00b2\u00b3])");

    private FolderImportPortableName() {}

    static String normalize(String source) {
        if (source == null) return null;
        String value = Normalizer.normalize(source, Normalizer.Form.NFC);
        if (value.isEmpty() || value.equals(".") || value.equals("..")
                || value.getBytes(StandardCharsets.UTF_8).length > 255) return null;
        int last = value.codePointBefore(value.length());
        if (last == '.' || last == 0x85 || Character.isWhitespace(last)
                || Character.isSpaceChar(last)) return null;
        for (int offset = 0; offset < value.length();) {
            int cp = value.codePointAt(offset);
            if (cp < 32 || cp == 127 || (cp >= 0xd800 && cp <= 0xdfff)
                    || "/\\:<>\"|?*".indexOf(cp) >= 0) return null;
            offset += Character.charCount(cp);
        }
        int dot = value.indexOf('.');
        String stem = dot < 0 ? value : value.substring(0, dot);
        stem = stem.replaceFirst(" +$", "").toUpperCase(Locale.ROOT);
        return DEVICE.matcher(stem).matches() ? null : value;
    }
}
