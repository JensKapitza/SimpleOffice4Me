package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Test;

public class PdfRasterGeometryTest {
    @Test public void boundsReaderRasterOnBothAxesAndPixelCount() {
        for (int[] source : new int[][]{{595, 842}, {842, 595}, {1, Integer.MAX_VALUE},
                {Integer.MAX_VALUE, 1}, {Integer.MAX_VALUE, Integer.MAX_VALUE}, {100, 10000}, {1000, 2000}}) {
            for (int requested : new int[]{Integer.MIN_VALUE, 320, 720, 2048, Integer.MAX_VALUE}) {
                int[] dims = PdfRasterGeometry.readerDimensions(source[0], source[1], requested);
                assertTrue(dims[0] >= 1 && dims[0] <= Math.max(320, Math.min(2048, requested)));
                assertTrue(dims[1] >= 1 && dims[1] <= 4096);
                assertTrue((long) dims[0] * dims[1] <= 8_000_000);
            }
        }
    }

    @Test public void retainsNormalPageScaleAndBoundsLongPages() {
        int[] normal = PdfRasterGeometry.readerDimensions(612, 792, 720);
        assertEquals(720, normal[0]);
        assertTrue(Math.abs(normal[1] - 720d * 792 / 612) < 1);
        int[] longPage = PdfRasterGeometry.readerDimensions(100, 10000, 2048);
        assertTrue(longPage[0] < 320);
        assertTrue(Math.abs(longPage[0] - longPage[1] / 100d) < 1);
    }

    @Test public void rejectsInvalidSourceDimensions() {
        for (int[] source : new int[][]{{0, 1}, {1, 0}, {-1, 2}}) {
            try {
                PdfRasterGeometry.readerDimensions(source[0], source[1], 720);
                fail("Invalid source geometry accepted");
            } catch (IllegalArgumentException expected) {
                // Invalid pages never reach bitmap allocation.
            }
        }
    }

    @Test public void keepsOcrLimitsAndRotation() {
        int[] portrait = PdfOcrRaster.dimensions(595, 842, 0);
        int[] landscape = PdfOcrRaster.dimensions(595, 842, 90);
        assertArrayEquals(new int[]{portrait[1], portrait[0]}, landscape);
        assertTrue(PdfOcrRaster.validDimensions(portrait[0], portrait[1]));
        int[] extreme = PdfOcrRaster.dimensions(Integer.MAX_VALUE, Integer.MAX_VALUE, 0);
        assertTrue(PdfOcrRaster.validDimensions(extreme[0], extreme[1]));
    }
}
