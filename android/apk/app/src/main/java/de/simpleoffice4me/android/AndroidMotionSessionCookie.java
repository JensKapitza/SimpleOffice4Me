package de.simpleoffice4me.android;

import java.util.regex.Pattern;

/** Only the bundled Flask auth cookie participates in a native motion request. */
final class AndroidMotionSessionCookie {
    private static final String NAME = "session";
    private static final Pattern VALUE = Pattern.compile("[A-Za-z0-9._-]{1,4096}");

    private AndroidMotionSessionCookie() {}

    static String fromHeader(String header) {
        if (header == null || header.length() > 32768) return "";
        String session = "";
        for (String cookie : header.split(";")) {
            int separator = cookie.indexOf('=');
            if (separator < 0 || !NAME.equals(cookie.substring(0, separator).trim())) continue;
            String value = cookie.substring(separator + 1).trim();
            // An ambiguous or malformed authorization identity must fail closed.
            if (!session.isEmpty() || !VALUE.matcher(value).matches()) return "";
            session = NAME + "=" + value;
        }
        return session;
    }
}
