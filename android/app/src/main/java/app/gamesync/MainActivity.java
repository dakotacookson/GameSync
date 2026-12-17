package app.gamesync;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.net.HttpURLConnection;
import java.net.URL;

/** Shows the SaveFerry interface, which the background service serves on 127.0.0.1. */
public class MainActivity extends Activity {
    private static final String UI = "http://127.0.0.1:8765/";
    private WebView web;
    private final Handler main = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                // Links out of the app (a new SaveFerry release) open in the browser.
                if (url != null && !url.startsWith(UI) && (url.startsWith("https:") || url.startsWith("http:"))) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                    } catch (Exception ignored) {
                    }
                    return true;
                }
                return false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                // The "Starting" page must never be somewhere Back can return to.
                if (url != null && url.startsWith(UI)) view.clearHistory();
            }
        });
        web.setBackgroundColor(0xFF0A131C);
        web.loadData("<body style='background:#0a131c;color:#aab;font-family:sans-serif;"
                + "display:flex;align-items:center;justify-content:center;height:90vh'>Starting SaveFerry…</body>",
                "text/html", "utf-8");
        setContentView(web);

        startForegroundService(new Intent(this, GameSyncService.class));
        askPermissions();
        waitForEngine(0);
    }

    @Override
    protected void onResume() {
        super.onResume();
        askBattery();
        // Back on screen but not showing the interface (an earlier bug, or the engine restarting):
        // load it again instead of leaving a blank page.
        String url = web.getUrl();
        if (url == null || !url.startsWith(UI)) waitForEngine(0);
    }

    /** SaveFerry decides when saves move, so Android's battery saver must not hold it back while
     *  the screen is off. Asked once the file access is sorted, and at most once a day after "Not now". */
    private void askBattery() {
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        if (pm == null || pm.isIgnoringBatteryOptimizations(getPackageName())) return;
        if (Build.VERSION.SDK_INT >= 30 && !Environment.isExternalStorageManager()) return;
        android.content.SharedPreferences prefs = getSharedPreferences("gamesync", MODE_PRIVATE);
        long now = System.currentTimeMillis();
        if (now - prefs.getLong("battery_asked", 0) < 24L * 3600 * 1000) return;
        prefs.edit().putLong("battery_asked", now).apply();
        new AlertDialog.Builder(this)
                .setTitle("Let SaveFerry run in the background")
                .setMessage("SaveFerry moves your saves between devices, even while the screen is off. "
                        + "Android's battery saver can pause it until you wake the device. "
                        + "Choose \"Allow\" on the next screen so saves keep moving.")
                .setPositiveButton("Continue", (d, w) -> {
                    try {
                        startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                Uri.parse("package:" + getPackageName())));
                    } catch (android.content.ActivityNotFoundException e) {
                        startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
                    }
                })
                .setNegativeButton("Not now", null)
                .show();
    }

    private void askPermissions() {
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
        if (Build.VERSION.SDK_INT >= 30) {
            if (!Environment.isExternalStorageManager()) {
                new AlertDialog.Builder(this)
                        .setTitle("Allow access to your files")
                        .setMessage("SaveFerry looks for emulator saves on your storage and SD cards. "
                                + "Turn on \"Allow access to manage all files\" on the next screen.")
                        .setPositiveButton("Continue", (d, w) -> startActivity(new Intent(
                                Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                Uri.parse("package:" + getPackageName()))))
                        .setNegativeButton("Not now", null)
                        .show();
            }
        } else {
            requestPermissions(new String[]{Manifest.permission.READ_EXTERNAL_STORAGE,
                    Manifest.permission.WRITE_EXTERNAL_STORAGE}, 2);
        }
    }

    /** Poll until the engine's web server answers, then show it. */
    private void waitForEngine(final int attempt) {
        new Thread(() -> {
            boolean up = false;
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(UI + "api/ping").openConnection();
                c.setConnectTimeout(1000);
                c.setReadTimeout(1000);
                up = c.getResponseCode() == 200;
                c.disconnect();
            } catch (Exception ignored) {
            }
            final boolean ready = up;
            main.post(() -> {
                if (ready) {
                    web.loadUrl(UI);
                } else if (attempt < 120) {
                    main.postDelayed(() -> waitForEngine(attempt + 1), 500);
                } else {
                    web.loadData("<body style='background:#0a131c;color:#e88;font-family:sans-serif;padding:24px'>"
                            + "SaveFerry could not start. Close the app and open it again.</body>",
                            "text/html", "utf-8");
                }
            });
        }).start();
    }

    /** Back: the interface closes an open dialog or returns to the overview first; on the overview
     *  the app goes to the background like Home (it keeps syncing), never to a blank page. */
    @Override
    public void onBackPressed() {
        String url = web.getUrl();
        if (url == null || !url.startsWith(UI)) {
            moveTaskToBack(true);
            return;
        }
        web.evaluateJavascript("(window.saveferryBack && window.saveferryBack()) ? 'handled' : ''",
                result -> { if (result == null || !result.contains("handled")) moveTaskToBack(true); });
    }
}
