package de.simpleoffice4me.android;

/** Bounds fresh loopback authorization checks without relaxing the signed page/session boundary. */
final class AndroidMotionPreflight {
    enum Check { ALLOWED, DENIED, RETRYABLE_IO }
    enum Action { CAPTURE, BLOCK, UNAVAILABLE, RECHECK_COOKIE, RETRY_TRANSPORT }

    private AndroidMotionPreflight() {}

    static Action afterCheck(Check check, String requestedCookie, String currentCookie,
            boolean allowRefresh, boolean allowRetry) {
        if (check == Check.DENIED || currentCookie.isEmpty()) return Action.BLOCK;
        boolean sameCookie = requestedCookie.equals(currentCookie);
        if (check == Check.RETRYABLE_IO) {
            if (!sameCookie) return Action.BLOCK;
            return allowRetry ? Action.RETRY_TRANSPORT : Action.UNAVAILABLE;
        }
        if (sameCookie) return Action.CAPTURE;
        return allowRefresh ? Action.RECHECK_COOKIE : Action.BLOCK;
    }
}
