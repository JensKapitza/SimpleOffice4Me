package de.simpleoffice4me.android;

/** Frozen scalar or vector magnitude from one fresh reading. No raw trace. */
record AndroidMotionSample(Kind kind, double magnitude) {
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
        return boundedReading(kind, values);
    }

    static boolean isCachedState(boolean onChange, Kind kind, float[] values, long startedAt, long eventAt) {
        return onChange && eventAt > 0 && eventAt < startedAt && boundedReading(kind, values) != null;
    }

    private static AndroidMotionSample boundedReading(Kind kind, float[] values) {
        if (kind == null || values == null || values.length < (kind.vector ? 3 : 1)) return null;
        double value = kind.vector ? Math.hypot(Math.hypot(values[0], values[1]), values[2]) : values[0];
        if (kind.vector && (!Float.isFinite(values[0]) || !Float.isFinite(values[1]) || !Float.isFinite(values[2]))) return null;
        return Double.isFinite(value) && value >= kind.minimum && value <= kind.maximum
                ? new AndroidMotionSample(kind, value) : null;
    }

    String unit() { return kind.unit; }
}
