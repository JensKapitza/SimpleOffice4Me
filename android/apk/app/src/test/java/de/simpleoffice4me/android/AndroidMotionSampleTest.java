package de.simpleoffice4me.android;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.assertNull;
import static de.simpleoffice4me.android.AndroidMotionSample.Kind.*;

public final class AndroidMotionSampleTest {
    @Test
    public void scalarUnitsAndBoundsIncludeSignedTemperature() {
        assertReading(LIGHT, 123, "lx");
        assertReading(PRESSURE, 1013.25f, "hPa");
        assertReading(PROXIMITY, 4, "cm");
        assertReading(HUMIDITY, 100, "%");
        assertReading(AMBIENT_TEMPERATURE, -5.25f, "°C");
        assertNull(sample(LIGHT, -1));
        assertNull(sample(HUMIDITY, 101));
        assertNull(sample(AMBIENT_TEMPERATURE, -101));
        assertNull(sample(PRESSURE, Float.NaN));
    }

    @Test
    public void vectorStillRequiresThreeAxesAndReportsMagnitudeOnly() {
        AndroidMotionSample field = AndroidMotionSample.from(MAGNETIC_FIELD, new float[]{3, 4, 12}, 1, 2, 3);
        assertEquals(13, field.magnitude(), 0.00001);
        assertEquals("µT", field.unit());
        assertNull(sample(ACCELERATION, 4));
        assertNull(AndroidMotionSample.from(GRAVITY, new float[]{0, 0, Float.POSITIVE_INFINITY}, 1, 2, 3));
    }

    @Test
    public void oldSamplesAndNonAllowlistedKeysAreRejected() {
        assertNull(AndroidMotionSample.from(LIGHT, new float[]{2}, 10, 9, 20));
        assertNull(AndroidMotionSample.from(PRESSURE, new float[]{1000}, 1, 2, 800_000_000L));
        assertNull(AndroidMotionSample.Kind.byKey("unknown"));
        assertEquals(LINEAR_ACCELERATION, AndroidMotionSample.Kind.byKey("linear_acceleration"));
    }

    @Test
    public void onlyValidOldOnChangeStateCanExplainWaiting() {
        float[] light = {123};
        assertTrue(AndroidMotionSample.isCachedState(true, LIGHT, light, 20, 10));
        assertNull(AndroidMotionSample.from(LIGHT, light, 20, 10, 25));
        assertFalse(AndroidMotionSample.isCachedState(false, LIGHT, light, 20, 10));
        assertFalse(AndroidMotionSample.isCachedState(true, LIGHT, light, 20, 20));
        assertFalse(AndroidMotionSample.isCachedState(true, LIGHT, light, 20, 0));
        assertFalse(AndroidMotionSample.isCachedState(true, LIGHT, new float[]{Float.NaN}, 20, 10));
    }

    @Test
    public void reconstructsReportedDeviceTimeFromMonotonicAge() {
        var sample = AndroidMotionSample.from(LIGHT, new float[]{25}, 1_000_000_000L, 1_250_000_000L, 1_300_000_000L);
        assertEquals(1_800_000_000_120L, sample.capturedAtMillis(1_800_000_000_200L, 1_330_000_000L));
    }

    private static AndroidMotionSample sample(AndroidMotionSample.Kind kind, float value) {
        return AndroidMotionSample.from(kind, new float[]{value}, 1, 2, 3);
    }

    private static void assertReading(AndroidMotionSample.Kind kind, float value, String unit) {
        AndroidMotionSample measured = sample(kind, value);
        assertEquals(value, measured.magnitude(), 0.00001);
        assertEquals(unit, measured.unit());
    }
}
