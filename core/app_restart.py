"""Restart of the app (used by core/app_pack.restart_app). It is a pack module: it can be tuned without a new APK.

Android: the launch intent is started NOW (the app is in the foreground, so the system allows it), an alarm is
set as a backup, and the old process is ended a moment later.
"""
import threading


def restart():
    from jnius import autoclass
    activity = autoclass("org.kivy.android.PythonActivity").mActivity
    intent_cls = autoclass("android.content.Intent")
    process = autoclass("android.os.Process")
    intent = activity.getPackageManager().getLaunchIntentForPackage(activity.getPackageName())
    intent.addFlags(intent_cls.FLAG_ACTIVITY_NEW_TASK | intent_cls.FLAG_ACTIVITY_CLEAR_TASK)
    activity.startActivity(intent)
    try:
        pending_cls = autoclass("android.app.PendingIntent")
        pending = pending_cls.getActivity(activity, 0, intent,
                                          pending_cls.FLAG_IMMUTABLE | pending_cls.FLAG_CANCEL_CURRENT)
        alarm = activity.getSystemService(autoclass("android.content.Context").ALARM_SERVICE)
        alarm.set(0, autoclass("java.lang.System").currentTimeMillis() + 1500, pending)
    except Exception:
        pass                    # the backup is optional
    threading.Timer(0.9, lambda: process.killProcess(process.myPid())).start()
    return True
