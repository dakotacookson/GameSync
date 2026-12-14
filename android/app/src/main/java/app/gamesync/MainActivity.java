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
import android.provider.Settings;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.net.HttpURLConnection;
import java.net.URL;

/** Shows the GameSync interface, which the background service serves on 127.0.0.1. */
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
        web.setWebViewClient(new WebViewClient());
        web.setBackgroundColor(0xFF0F1016);
        web.loadData("<body style='background:#0f1016;color:#aab;font-family:sans-serif;"
                + "display:flex;align-items:center;justify-content:center;height:90vh'>Starting GameSync…</body>",
                "text/html", "utf-8");
        setContentView(web);

        startForegroundService(new Intent(this, GameSyncService.class));
        askPermissions();
        waitForEngine(0);
    }

    private void askPermissions() {
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
        if (Build.VERSION.SDK_INT >= 30) {
            if (!Environment.isExternalStorageManager()) {
                new AlertDialog.Builder(this)
                        .setTitle("Allow access to your files")
                        .setMessage("GameSync looks for emulator saves on your storage and SD cards. "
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
                    web.loadData("<body style='background:#0f1016;color:#e88;font-family:sans-serif;padding:24px'>"
                            + "GameSync could not start. Close the app and open it again.</body>",
                            "text/html", "utf-8");
                }
            });
        }).start();
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
