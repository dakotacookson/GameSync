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

/** Runs the GameSync engine (Python) in the background, with its local web UI on 127.0.0.1:8765. */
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
                .setContentTitle("GameSync")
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
        // The built-in Syncthing (runs under this app, with its file access); "" when absent.
        java.io.File st = new java.io.File(getApplicationInfo().nativeLibraryDir, "libsyncthing.so");
        final String syncthingBin = st.exists() ? st.getAbsolutePath() : "";
        Thread t = new Thread(() -> {
            try {
                Python.getInstance().getModule("gamesync.android_main").callAttr("start", dataDir, syncthingBin);
            } catch (Throwable e) {
                Log.e("GameSync", "engine stopped", e);
            } finally {
                running = false;
            }
        }, "gamesync-engine");
        t.setDaemon(true);
        t.start();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
