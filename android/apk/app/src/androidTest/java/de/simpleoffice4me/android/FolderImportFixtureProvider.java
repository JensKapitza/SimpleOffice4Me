package de.simpleoffice4me.android;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.provider.DocumentsContract.Document;

import java.util.Arrays;
import java.util.List;

/** Synthetic read-only document metadata, used only in the instrumentation APK. */
public final class FolderImportFixtureProvider extends ContentProvider {
    static final String AUTHORITY = "de.simpleoffice4me.android.test.folder-metadata";
    static final String CURRENT_TREE = "current";
    static final String LEGACY_TREE = "legacy";
    static final long FILE_TIME = 1_700_000_000_123L;

    @Override public boolean onCreate() {
        return true;
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection,
            String[] selectionArgs, String sortOrder) {
        List<String> path = uri.getPathSegments();
        if (projection == null || path.size() < 4 || path.size() > 5
                || !"tree".equals(path.get(0)) || !"document".equals(path.get(2))
                || !path.get(1).equals(path.get(3))) {
            throw new IllegalArgumentException("Invalid synthetic document request");
        }
        String id = path.get(1);
        boolean legacy = LEGACY_TREE.equals(id);
        if (!legacy && !CURRENT_TREE.equals(id)) {
            throw new IllegalArgumentException("Unknown synthetic tree");
        }
        boolean children = path.size() == 5 && "children".equals(path.get(4));
        if (path.size() == 5 && !children) {
            throw new IllegalArgumentException("Invalid synthetic children route");
        }
        if (children && legacy && Arrays.asList(projection).contains(Document.COLUMN_LAST_MODIFIED)) {
            throw new IllegalArgumentException("Fixture does not implement optional timestamps");
        }
        MatrixCursor results = new MatrixCursor(projection);
        if (!children) {
            addRow(results, projection, id, Document.MIME_TYPE_DIR, null);
        } else if (legacy) {
            addRow(results, projection, "legacy.txt", "text/plain", null);
        } else {
            // Deliberately reverse row order: the SQLite inventory sorts by path.
            addRow(results, projection, "e-invalid.txt", "text/plain", Long.MAX_VALUE);
            addRow(results, projection, "d-text.txt", "text/plain", String.valueOf(FILE_TIME));
            addRow(results, projection, "c-unknown.txt", "text/plain", null);
            addRow(results, projection, "b-known.txt", "text/plain", FILE_TIME);
            addRow(results, projection, "a-epoch.txt", "text/plain", 0L);
        }
        return results;
    }

    private static void addRow(MatrixCursor result, String[] projection, String name, String mime, Object time) {
        Object[] values = new Object[projection.length];
        for (int i = 0; i < projection.length; i++) {
            switch (projection[i]) {
                case Document.COLUMN_DOCUMENT_ID:
                case Document.COLUMN_DISPLAY_NAME:
                    values[i] = name;
                    break;
                case Document.COLUMN_MIME_TYPE:
                    values[i] = mime;
                    break;
                case Document.COLUMN_SIZE:
                    values[i] = 4L;
                    break;
                case Document.COLUMN_LAST_MODIFIED:
                    values[i] = time;
                    break;
                default:
                    throw new IllegalArgumentException("Unexpected synthetic metadata column");
            }
        }
        result.addRow(values);
    }

    @Override public String getType(Uri uri) {
        return null;
    }

    @Override public Uri insert(Uri uri, ContentValues values) {
        throw new UnsupportedOperationException();
    }

    @Override public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException();
    }

    @Override public int delete(Uri uri, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException();
    }
}
