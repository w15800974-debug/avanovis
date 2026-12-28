<div dir="rtl" align="right">

# آوانویس (Avanovis)

اپلیکیشن دسکتاپ سبک، سریع و حرفه‌ای تبدیل صوت به متن **فارسی و انگلیسی** برای **اوبونتو (سازگار با Wayland)** با رابط کاربری ۱۰۰٪ فارسی و راست‌به‌چپ (RTL) و فونت **وزیرمتن (Vazirmatn)**.

## ویژگی‌های کلیدی

- **تبدیل صوت به متن با Gemini API**
  - ضبط زنده و لحظه‌ای با `gemini-transcribe-live-1` (WebSocket BidiGenerateContent)
  - تبدیل فایل‌های صوتی (تا ۸ ساعت) با `gemini-transcribe-1` (پشتیبانی از Files API و پردازش پس‌زمینه)
  - پشتیبانی طبیعی از جملات ترکیبی **فارسی + انگلیسی** (اصطلاحات انگلیسی با حروف لاتین نوشته می‌شوند)
  - قابلیت تعریف **واژگان سفارشی (Custom Vocabulary)** برای تشخیص دقیق اصطلاحات فنی
  - حالت `verbatim`، `smart` و تفکیک گوینده‌ها (`Speaker Diarization`)
- **استفاده در کل سیستم (System-Wide) روی Wayland**
  - شورتکات سراسری قابل تنظیم (پیش‌فرض: `Super + Alt + R`) با ثبت خودکار در GNOME
  - دستور سریع CLI (`avanovis --toggle-record`) برای KDE، Sway، Hyprland و سایر میزکارهای Wayland
  - نوار شناور سبک و شفاف حین ضبط (با نمایش موج صدا، تایمر و پیش‌نمایش زنده بدون دزدیدن فوکوس پنجره فعال)
  - حضور دائمی در **سینی سیستم (System Tray)** از طریق `StatusNotifierItem` بومی (بدون وابستگی به AppIndicator قدیمی)
  - درج مستقیم در پنجره فعال (پشتیبانی از **XDG RemoteDesktop Portal** بدون نیاز به روت و مستقل از چیدمان فارسی/انگلیسی صفحه‌کلید، به همراه `ydotool`، `wtype` و `xdotool` به‌عنوان جایگزین)
- **موتور مستقل تمیزکاری متن**
  - دو گزینه کاملاً مجزا با امکان **بازگشت یک‌کلیکه به متن خام** و نمایش **مقایسه (Diff)**:
    1. اصلاح اصطلاحات و کلمات انگلیسی که اشتباه یا فارسی تبدیل شده‌اند
    2. حذف تکرارها، تپق‌ها و حرف‌های اضافه و مرتب‌سازی متن با حفظ کامل منظور اصلی
  - پشتیبانی هم‌زمان از **Gemini API** (پیش‌فرض: `gemini-helium` با کنترل `thinking_level`) و **هر API سازگار با OpenAI** (مثل **9Router**، **Ollama**، **LM Studio**، **OpenRouter**، **OpenAI** و...) با Base URL و کلید دلخواه و بدون هیچ محدودیت CORS
- **بسیار سبک و بدون وابستگی سنگین**
  - ساخته شده با Python 3 + GTK3 + WebKit2GTK 4.1 + Cairo/Pango (حجم فایل `.deb` حدود ~۱ مگابایت!)
  - کلاینت WebSocket و System Tray تماماً داخلی (بدون نیاز به Electron یا پکیج‌های سنگین)

## نصب روی اوبونتو

آخرین فایل `.deb` را از بخش [Releases](https://github.com/w15800974-debug/avanovis/releases) دانلود کرده و نصب کنید:

```bash
sudo apt install ./avanovis_1.1.0_all.deb
```

## نصب روی ویندوز (۱۰ و ۱۱)

از بخش [Releases](https://github.com/w15800974-debug/avanovis/releases) یکی از فایل‌های زیر را دانلود و اجرا کنید (بدون نیاز به نصب پایتون یا دسترسی ادمین):
- **نصاب استاندارد:** `Avanovis-1.1.0-windows-x64-setup.exe`
- **نسخه پرتابل:** `Avanovis-1.1.0-windows-x64-portable.zip`

امکانات ویندوز شامل همان رابط کاربری ۱۰۰٪ فارسی و RTL (با Edge WebView2)، سینی سیستم (`pystray`)، شورتکات سراسری (`RegisterHotKey`)، پنجره کوچک شناور همیشه-رو بدون دزدیدن فوکوس (`WS_EX_TOPMOST | WS_EX_NOACTIVATE`) و درج مستقیم متن یونیکد فارسی/انگلیسی (`SendInput`) است.

سپس از منوی برنامه‌ها **آوانویس** را اجرا کنید یا در ترمینال بنویسید:

```bash
avanovis
```

### کلیدهای دستوری CLI

```bash
avanovis                  # باز کردن پنجره اصلی
avanovis --hidden         # اجرا در پس‌زمینه (System Tray)
avanovis --toggle-record  # شروع یا توقف ضبط سریع سراسری
avanovis --stop-record    # توقف ضبط و درج متن
avanovis --cancel-record  # لغو ضبط جاری
avanovis --version        # نمایش نسخه برنامه
```

### فعال‌سازی درج مستقیم در اوبونتو Wayland

1. در بخش **تنظیمات ← شورتکات سراسری و درج مستقیم در Wayland**، روی دکمه **«فعال‌سازی جای‌گذاری خودکار Wayland»** بزنید.
2. فقط یک‌بار مجوز صفحه‌کلید را در پنجره GNOME تأیید کنید (`restore_token` ذخیره می‌شود).
3. از آن به بعد، هر جا کلید ترکیبی (پیش‌فرض `Super + Alt + R`) را بزنید، صدا ضبط شده و متن نهایی حتی روی چیدمان صفحه‌کلید **فارسی** مستقیم در پنجره فعال درج می‌شود.

## ساخت محلی بسته `.deb`

```bash
chmod +x packaging/build_deb.sh
./packaging/build_deb.sh 1.0.0 dist
```

## اجرای تست‌ها

```bash
python3 -m unittest discover -s tests -v
```

## سازنده

طراحی و توسعه توسط **علی حاجیان (Ali Hajjian)**
- گیت‌هاب: [https://github.com/w15800974-debug](https://github.com/w15800974-debug)

## مجوز

منتشر شده تحت مجوز [MIT](LICENSE). فونت وزیرمتن (Vazirmatn) تحت مجوز SIL OFL 1.1 قرار دارد.

</div>
