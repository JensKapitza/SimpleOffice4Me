package de.simpleoffice4me.android;

/** Fit a PDF page inside raster limits before allocating native pixel storage. */
final class PdfRasterGeometry {
    private static final int READER_MIN_WIDTH = 320;
    private static final int READER_MAX_WIDTH = 2048;
    private static final int READER_MAX_HEIGHT = 4096;
    private static final int READER_MAX_PIXELS = 8_000_000;

    private PdfRasterGeometry() {}

    static int[] readerDimensions(int sourceWidth, int sourceHeight, int requestedWidth) {
        int width = Math.max(READER_MIN_WIDTH, Math.min(READER_MAX_WIDTH, requestedWidth));
        return fit(sourceWidth, sourceHeight, width, READER_MAX_HEIGHT, READER_MAX_PIXELS);
    }

    static int[] fit(int sourceWidth, int sourceHeight, int maxWidth, int maxHeight, int maxPixels) {
        if (sourceWidth < 1 || sourceHeight < 1 || maxWidth < 1 || maxHeight < 1 || maxPixels < 1) {
            throw new IllegalArgumentException("Invalid PDF raster geometry");
        }
        double scale = Math.min(Math.min((double) maxWidth / sourceWidth, (double) maxHeight / sourceHeight),
                Math.sqrt((double) maxPixels / ((double) sourceWidth * sourceHeight)));
        int width = Math.max(1, Math.min(Math.min(maxWidth, maxPixels), (int) Math.floor(sourceWidth * scale)));
        int height = Math.max(1, Math.min(Math.min(maxHeight, maxPixels / width), (int) Math.floor(sourceHeight * scale)));
        return new int[]{width, height};
    }
}
