"""Persian texts of Settings > App tools > App online update (screens/app_pack_screen.py)."""

AP_EXACT = {
    "App online update": "به‌روزرسانی آنلاین برنامه",
    "Running: built-in version": "در حال اجرا: نسخه داخلی برنامه",
    "Check for update": "بررسی به‌روزرسانی",
    "Restart app now": "راه‌اندازی مجدد برنامه",
    "Go back to the previous version": "بازگشت به نسخه قبلی",
    "Use the built-in version": "استفاده از نسخه داخلی",
    "Automatic check: ON": "بررسی خودکار: روشن",
    "Automatic check: OFF": "بررسی خودکار: خاموش",
    "Checking for a new version...": "در حال بررسی نسخه جدید...",
    "Already up to date": "به‌روز است",
    "No online app version is published yet": "هنوز نسخه آنلاینی برای برنامه منتشر نشده است",
    "There is no previous version": "نسخه قبلی وجود ندارد",
    "Ready: built-in version (tap Restart app now)": "آماده: نسخه داخلی (روی «راه‌اندازی مجدد برنامه» بزنید)",
    "Went back. Tap Restart app now.": "بازگشت انجام شد. روی «راه‌اندازی مجدد برنامه» بزنید.",
    "The built-in version will be used after the restart. Tap Restart app now.":
        "بعد از راه‌اندازی مجدد، نسخه داخلی استفاده می‌شود. روی «راه‌اندازی مجدد برنامه» بزنید.",
    "Close the app completely and open it again to use the new version.":
        "برنامه را کامل ببندید و دوباره باز کنید تا نسخه جدید اعمال شود.",
    "Most of the app's Python code (screens, texts, download logic, settings) can be updated from GitHub "
    "without a new APK: only the changed files are downloaded, then the app restarts. A new version is "
    "checked first; if the app cannot start with it, the previous version or the built-in one is used. "
    "Changes to the native part (Java, permissions, libraries) still need a new APK.":
        "بیشتر کد پایتون برنامه (صفحه‌ها، متن‌ها، منطق دانلود، تنظیمات) بدون APK جدید از GitHub به‌روز می‌شود: "
        "فقط فایل‌های تغییرکرده دانلود می‌شوند و بعد برنامه دوباره راه‌اندازی می‌شود. نسخه‌ی جدید اول بررسی "
        "می‌شود؛ اگر برنامه با آن شروع نشود، نسخه قبلی یا نسخه داخلی استفاده می‌شود. تغییر بخش بومی (Java، "
        "مجوزها، کتابخانه‌ها) هنوز APK جدید می‌خواهد.",
}

AP_PATTERNS = [
    (r"Ready: (.+) \(tap Restart app now\)", "آماده: {0} (روی «راه‌اندازی مجدد برنامه» بزنید)"),
    (r"New version downloaded: (.+) \((\d+) files\)\. Tap Restart app now\.",
     "نسخه جدید دانلود شد: {0} ({1} فایل). روی «راه‌اندازی مجدد برنامه» بزنید."),
]
