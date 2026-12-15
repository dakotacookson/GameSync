package app.gamesync;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/** Runs the SaveFerry engine (Python) in the background, with its local web UI on 127.0.0.1:8765. */
public class GameSyncService extends Service {
    private static final String CHANNEL = "gamesync";
    private static volatile boolean running = false;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Background sync",
                NotificationManager.IMPORTANCE_MIN));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(this, CHANNEL)
                .setContentTitle("SaveFerry")
                .setContentText("Keeping your saves in sync")
                .setSmallIcon(R.drawable.ic_sync)
                .setContentIntent(open)
                .setOngoing(true)
                .build();
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(1, n);
        }
        startEngine();
        return START_STICKY;
    }

    private synchronized void startEngine() {
        if (running) return;
        running = true;
        if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
        final String dataDir = getFilesDir().getAbsolutePath();
        writeInstalledPackages(dataDir);
        // The built-in Syncthing (runs under this app, with its file access); "" when absent.
        java.io.File st = new java.io.File(getApplicationInfo().nativeLibraryDir, "libsyncthing.so");
        final String syncthingBin = st.exists() ? st.getAbsolutePath() : "";
        Thread t = new Thread(() -> {
            try {
                Python.getInstance().getModule("gamesync.android_main").callAttr("start", dataDir, syncthingBin);
            } catch (Throwable e) {
                Log.e("SaveFerry", "engine stopped", e);
            } finally {
                running = false;
            }
        }, "gamesync-engine");
        t.setDaemon(true);
        t.start();
    }

    /** Installed apps, one package name per line, so SaveFerry can tell an app that is not installed
     *  from one whose saves Android keeps private (Android/data is closed to other apps since 11). */
    private void writeInstalledPackages(String dataDir) {
        try {
            StringBuilder sb = new StringBuilder();
            for (android.content.pm.ApplicationInfo ai : getPackageManager().getInstalledApplications(0)) {
                sb.append(ai.packageName).append('\n');
            }
            java.io.File tmp = new java.io.File(dataDir, "android_packages.txt.tmp");
            try (java.io.FileOutputStream out = new java.io.FileOutputStream(tmp)) {
                out.write(sb.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
            }
            tmp.renameTo(new java.io.File(dataDir, "android_packages.txt"));
        } catch (Exception e) {
            Log.w("SaveFerry", "could not list installed apps", e);
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
