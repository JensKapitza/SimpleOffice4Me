package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;

import org.junit.Test;

public class PdfOcrRasterTest {
    @Test public void capsBothAxesAndPixelsAtEachRotation() {
        for (int[] source : new int[][]{{595, 842}, {842, 595}, {1, Integer.MAX_VALUE},
                {Integer.MAX_VALUE, 1}, {Integer.MAX_VALUE, Integer.MAX_VALUE}}) {
            for (int angle : new int[]{0, 90, 180, 270}) {
                int[] dims = PdfOcrRaster.dimensions(source[0], source[1], angle);
                assertTrue(PdfOcrRaster.validDimensions(dims[0], dims[1]));
            }
        }
        assertFalse(PdfOcrRaster.validDimensions(2200, 2200));
        int[] portrait = PdfOcrRaster.dimensions(595, 842, 0);
        int[] landscape = PdfOcrRaster.dimensions(595, 842, 90);
        assertArrayEquals(new int[]{portrait[1], portrait[0]}, landscape);
        assertArrayEquals(new float[]{320, 0, 320, 200, 0, 0},
                PdfOcrRaster.destinationCorners(320, 200, 90), 0f);
        assertFalse(PdfOcrRaster.validRequest(0, 0));
        assertFalse(PdfOcrRaster.validRequest(1, 45));
    }

    @Test public void acceptsExactBoundedGray8Frame() throws IOException {
        ByteArrayOutputStream payload = new ByteArrayOutputStream();
        byte[] gray = {0, 0x15, (byte) 0xff, (byte) 0xc0};
        DataOutputStream data = new DataOutputStream(payload);
        PdfOcrRaster.writeHeader(data, 2, 2);
        data.write(gray);
        PdfOcrRaster raster = PdfOcrRaster.read(new ByteArrayInputStream(payload.toByteArray()));
        assertEquals(2, raster.width);
        assertEquals(2, raster.height);
        assertArrayEquals(gray, raster.gray);
    }

    @Test public void rejectsBadMagicBoundsTruncationAndTrailingBytes() throws IOException {
        rejected(0, 2, 2, 4);
        rejected(0x534f5031, Integer.MAX_VALUE, 2, 0);
        rejected(0x534f5031, 2200, 2200, 0);
        rejected(0x534f5031, 2, 2, 3);
        rejected(0x534f5031, 2, 2, 5);
    }

    private static void rejected(int magic, int width, int height, int bytes) throws IOException {
        ByteArrayOutputStream payload = new ByteArrayOutputStream();
        DataOutputStream data = new DataOutputStream(payload);
        data.writeInt(magic);
        data.writeInt(width);
        data.writeInt(height);
        data.write(new byte[bytes]);
        try {
            PdfOcrRaster.read(new ByteArrayInputStream(payload.toByteArray()));
            fail("Malformed frame accepted");
        } catch (IOException expected) {
            // No malformed frame is handed to the recognizer.
        }
    }
}
