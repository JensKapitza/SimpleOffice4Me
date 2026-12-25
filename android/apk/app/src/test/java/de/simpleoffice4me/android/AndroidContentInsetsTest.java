package de.simpleoffice4me.android;

import org.junit.Test;

import static org.junit.Assert.assertEquals;

public class AndroidContentInsetsTest {
    @Test public void keyboardAndNavigationInsetsAreNotAddedTogether() {
        assertEquals(24, AndroidContentInsets.bottomPadding(24, 0));
        assertEquals(300, AndroidContentInsets.bottomPadding(24, 300));
        assertEquals(24, AndroidContentInsets.bottomPadding(24, 10));
        assertEquals(0, AndroidContentInsets.bottomPadding(0, 0));
    }
}
