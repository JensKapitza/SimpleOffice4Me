package de.simpleoffice4me.android;

/** Frozen scalar or vector magnitude from one fresh reading. No raw trace. */
record AndroidMotionSample(Kind kind, double magnitude, long eventNanos) {
    enum Kind {
        ACCELERATION("acceleration", "m/s²", 0, 2000, true),
        ANGULAR_SPEED("angular_speed", "rad/s", 0, 100, true),
        LINEAR_ACCELERATION("linear_acceleration", "m/s²", 0, 2000, true),
        GRAVITY("gravity", "m/s²", 0, 200, true),
        MAGNETIC_FIELD("magnetic_field", "µT", 0, 100000, true),
        LIGHT("light", "lx", 0, 1000000, false),
        PRESSURE("pressure", "hPa", 0, 2000, false),
        PROXIMITY("proximity", "cm", 0, 1000, false),
        AMBIENT_TEMPERATURE("ambient_temperature", "°C", -100, 150, false),
        HUMIDITY("humidity", "%", 0, 100, false);

        final String key;
        final String unit;
        final double minimum;
        final double maximum;
        final boolean vector;

        Kind(String key, String unit, double minimum, double maximum, boolean vector) {
            this.key = key;
            this.unit = unit;
            this.minimum = minimum;
            this.maximum = maximum;
            this.vector = vector;
        }

        static Kind byKey(String key) {
            for (Kind kind : values()) if (kind.key.equals(key)) return kind;
            return null;
        }
    }

    static AndroidMotionSample from(Kind kind, float[] values, long startedAt, long eventAt, long now) {
        if (startedAt <= 0 || eventAt < startedAt || eventAt > now || now - eventAt > 750_000_000L) return null;
        double value = boundedReading(kind, values);
        return Double.isFinite(value) ? new AndroidMotionSample(kind, value, eventAt) : null;
    }

    static boolean isCachedState(boolean onChange, Kind kind, float[] values, long startedAt, long eventAt) {
        return onChange && eventAt > 0 && eventAt < startedAt && Double.isFinite(boundedReading(kind, values));
    }

    private static double boundedReading(Kind kind, float[] values) {
        if (kind == null || values == null || values.length < (kind.vector ? 3 : 1)) return Double.NaN;
        double value = kind.vector ? Math.hypot(Math.hypot(values[0], values[1]), values[2]) : values[0];
        if (kind.vector && (!Float.isFinite(values[0]) || !Float.isFinite(values[1]) || !Float.isFinite(values[2]))) return Double.NaN;
        return Double.isFinite(value) && value >= kind.minimum && value <= kind.maximum
                ? value : Double.NaN;
    }

    /** Convert the Android elapsed-time event to device UTC, without forwarding a boot-time trace. */
    long capturedAtMillis(long wallMillis, long elapsedNanos) {
        return wallMillis - (elapsedNanos - eventNanos) / 1_000_000L;
    }

    String unit() { return kind.unit; }
}
