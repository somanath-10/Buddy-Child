package ai.buddy.fixturetext;

import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.Activity;
import android.app.Instrumentation;
import android.app.UiAutomation;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

public final class FixtureText extends Instrumentation {
    private String token;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        token = arguments.getString("synthetic");
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        if (token == null || !token.matches("[A-Za-z0-9_.-]{1,2048}")) {
            finish(Activity.RESULT_CANCELED, result);
            return;
        }
        UiAutomation ui = getUiAutomation();
        AccessibilityServiceInfo service = ui.getServiceInfo();
        service.flags |= AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
            | AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS;
        ui.setServiceInfo(service);
        AccessibilityNodeInfo field = null;
        for (int attempt = 0; field == null && attempt < 8; attempt++) {
            field = findFixtureField(ui.getRootInActiveWindow());
            for (AccessibilityWindowInfo window : ui.getWindows()) {
                if (field != null) break;
                field = findFixtureField(window.getRoot());
            }
            if (field == null) SystemClock.sleep(250);
        }
        result.putBoolean("fixture_field_found", field != null);
        Bundle input = new Bundle();
        input.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, token);
        boolean filled = field != null
            && field.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_SET_TEXT.getId(), input);
        token = null;
        result.putBoolean("fixture_text_set", filled);
        finish(filled ? Activity.RESULT_OK : Activity.RESULT_CANCELED, result);
    }

    private static AccessibilityNodeInfo findFixtureField(AccessibilityNodeInfo node) {
        if (node == null) return null;
        if (node.getPackageName() != null && "host.exp.exponent".contentEquals(node.getPackageName())
                && node.isEditable() && node.isPassword()
                && "fixture-token".equals(node.getViewIdResourceName())
                && node.getContentDescription() != null
                && "Fixture session token".contentEquals(node.getContentDescription())) return node;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = findFixtureField(node.getChild(i));
            if (child != null) return child;
        }
        return null;
    }
}
