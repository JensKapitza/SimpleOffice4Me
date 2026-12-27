package de.simpleoffice4me.android;

import java.util.UUID;

/** Process-only fresh-launch transaction; no authentication token or user data. */
final class AndroidLauncherReplacement {
    static final AndroidLauncherReplacement PROCESS = new AndroidLauncherReplacement();
    static final String INTERNAL_TICKET = "de.simpleoffice4me.android.REPLACEMENT_LAUNCH";
    enum Decision { WAIT, READY, FAILED }
    static final class Attempt {
        private final String ticket = UUID.randomUUID().toString();
        private Attempt() {}
    }

    private Attempt attempt;
    private Object former;
    private long started, budget;
    private boolean authStarted, claimed;
    private String retiredGeneration = "";
    private String completedTicket = "";
    private String completedGeneration = "";

    synchronized Attempt begin(Object former, String generation, long now, long timeout) {
        if (attempt != null || timeout <= 0) return null;
        this.former = former;
        if (generation != null && !generation.isEmpty()) retiredGeneration = generation;
        started = now;
        budget = timeout;
        authStarted = claimed = false;
        return attempt = new Attempt();
    }

    synchronized Decision preflight(Attempt expected, Object current, boolean allClean, long now) {
        if (expected == null || attempt != expected || authStarted) return Decision.FAILED;
        if (now - started >= budget || (current != null && current != former)) {
            clear();
            return Decision.FAILED;
        }
        if (current != null || !allClean) return Decision.WAIT;
        // The retiring Activity must be gone and its exact process barriers clean.
        authStarted = true;
        former = null;
        return Decision.READY;
    }

    synchronized String claimLaunch(Attempt expected, Object current, boolean allClean) {
        if (expected == null || attempt != expected || !authStarted || claimed
                || current != null || !allClean) return "";
        claimed = true;
        return expected.ticket;
    }

    synchronized boolean idle() { return attempt == null; }

    synchronized boolean allowsOrdinaryNavigation(String generation) {
        return idle() && generation != null && !generation.isEmpty() && !generation.equals(retiredGeneration);
    }

    synchronized boolean allowsRecreation(String ticket, String generation) {
        return allowsOrdinaryNavigation(generation) && completedTicket.equals(ticket)
                && completedGeneration.equals(generation);
    }

    synchronized boolean expectedLaunch(String ticket) {
        return attempt != null && claimed && attempt.ticket.equals(ticket);
    }

    synchronized boolean expectedLaunch(String ticket, String generation) {
        return expectedLaunch(ticket) && generation != null && !generation.isEmpty()
                && !generation.equals(retiredGeneration);
    }

    synchronized boolean completeLaunch(String ticket, String generation) {
        if (!expectedLaunch(ticket, generation)) return false;
        completedTicket = ticket;
        completedGeneration = generation;
        clear();
        return true;
    }

    synchronized void abort(Attempt expected) {
        if (expected != null && expected == attempt) clear();
    }

    private void clear() {
        attempt = null;
        former = null;
        authStarted = claimed = false;
    }
}
