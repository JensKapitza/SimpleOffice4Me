package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;

import org.junit.Test;

public final class FolderImportPortableNameTest {
    @Test
    public void rejectsNamesThatServerWouldRejectAfterPreflight() {
        String[] invalid = {null, "", ".", "..", "a/b", "a\\b", "a:b", "a<b", "a>b",
                "a\"b", "a|b", "a?b", "a*b", "a\u007f", "x\u00a0", "x\u0085", "x\u2003",
                "CON.txt", "CON .txt", "CONIN$", "CONOUT$.txt", "COM\u00b9.txt",
                "LPT\u00b2", "LPT\u00b3.x", "x.", "x ", "x\ud800", "\u65e5".repeat(86)};
        for (String name : invalid) assertNull(name, FolderImportPortableName.normalize(name));
    }

    @Test
    public void preservesPortableNamesAndNormalizesNfc() {
        String[] valid = {"a.txt", "COM10.txt", "LPT0", "CONSOLE", "AUXiliary", "a b",
                "a\u00a0b", ".hidden", "\u65e5".repeat(85), "\ud83d\ude00"};
        for (String name : valid) assertEquals(name, FolderImportPortableName.normalize(name));
        assertEquals("caf\u00e9", FolderImportPortableName.normalize("cafe\u0301"));
    }
}
