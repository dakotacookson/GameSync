package app.gamesync;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Starts background sync after the device boots or the app is updated. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        context.startForegroundService(new Intent(context, GameSyncService.class));
    }
}
