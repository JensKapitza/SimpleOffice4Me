package de.simpleoffice4me.android;

import java.io.DataInputStream;
import java.io.DataOutput;
import java.io.IOException;
import java.io.InputStream;

/** Small bounded gray8 pipe protocol; no document data travels in Binder messages. */
final class PdfOcrRaster {
    static final int RENDER = 1;
    static final int EXTRACT_TEXT = 2;
    static final String SOURCE = "source";
    static final String SINK = "sink";
    static final long MAX_PDF_BYTES = 64L * 1024 * 1024;
    static final int MAX_PAGE = 10_000;
    static final int MAX_EDGE = 2200;
    static final int MAX_PIXELS = 4_000_000;
    private static final int MAGIC = 0x534f5031; // SOP1

    final int width;
    final int height;
    final byte[] gray;

    private PdfOcrRaster(int width, int height, byte[] gray) {
        this.width = width;
        this.height = height;
        this.gray = gray;
    }

    static boolean validRequest(int page, int rotation) {
        return page >= 1 && page <= MAX_PAGE
                && (rotation == 0 || rotation == 90 || rotation == 180 || rotation == 270);
    }

    static boolean validDimensions(int width, int height) {
        return width >= 1 && width <= MAX_EDGE && height >= 1 && height <= MAX_EDGE
                && (long) width * height <= MAX_PIXELS;
    }

    static int[] dimensions(int sourceWidth, int sourceHeight, int rotation) {
        if (sourceWidth < 1 || sourceHeight < 1 || !validRequest(1, rotation)) {
            throw new IllegalArgumentException("Invalid PDF raster geometry");
        }
        boolean swapped = rotation == 90 || rotation == 270;
        int width = swapped ? sourceHeight : sourceWidth;
        int height = swapped ? sourceWidth : sourceHeight;
        double scale = Math.min(Math.min((double) MAX_EDGE / width, (double) MAX_EDGE / height),
                Math.sqrt((double) MAX_PIXELS / ((double) width * height)));
        return new int[]{Math.max(1, (int) Math.floor(width * scale)),
                Math.max(1, (int) Math.floor(height * scale))};
    }

    static float[] destinationCorners(int width, int height, int rotation) {
        switch (rotation) {
            case 0: return new float[]{0, 0, width, 0, 0, height};
            case 90: return new float[]{width, 0, width, height, 0, 0};
            case 180: return new float[]{width, height, 0, height, width, 0};
            case 270: return new float[]{0, height, 0, 0, width, height};
            default: throw new IllegalArgumentException("Invalid PDF rotation");
        }
    }

    static void writeHeader(DataOutput output, int width, int height) throws IOException {
        if (!validDimensions(width, height)) throw new IOException("Invalid PDF raster size");
        output.writeInt(MAGIC);
        output.writeInt(width);
        output.writeInt(height);
    }

    static PdfOcrRaster read(InputStream input) throws IOException {
        DataInputStream stream = new DataInputStream(input);
        if (stream.readInt() != MAGIC) throw new IOException("Invalid PDF raster framing");
        int width = stream.readInt();
        int height = stream.readInt();
        if (!validDimensions(width, height)) throw new IOException("Invalid PDF raster size");
        byte[] pixels = new byte[width * height];
        stream.readFully(pixels);
        if (stream.read() != -1) throw new IOException("Unexpected PDF raster trailing data");
        return new PdfOcrRaster(width, height, pixels);
    }
}
