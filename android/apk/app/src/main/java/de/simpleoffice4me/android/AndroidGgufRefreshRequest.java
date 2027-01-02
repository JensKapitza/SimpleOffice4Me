// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

/** UI-thread-only request for a fresh inventory after returning to the model manager. */
final class AndroidGgufRefreshRequest {
    private boolean pending;

    void request() { pending = true; }

    boolean isDue(boolean started, boolean idle) {
        return pending && started && idle;
    }

    void started() { pending = false; }
}
