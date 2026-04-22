# mavat-monitor

ניטור אוטומטי של תוכנית [תתל/140](https://mavat.iplan.gov.il/SV4/1/99005326980/310) במאגר תכנון ובנייה (מבא"ת).

## מה הסקריפט עושה

בכל ריצה:
1. טוען את דף התוכנית ב-Chromium headless (כולל המתנה של 5 שניות אחרי DOM יציב).
2. מחלץ שלושה בלוקים:
   - **סטטוס התוכנית** (לדוגמה: "הופקד", "בבדיקה", "אושרה")
   - **רשימת מסמכים** בקטגוריות "החלטות", "פרוטוקולים", "סדר יום"
   - **תאריך עדכון אחרון**
3. משווה מול `last_state.json`.
4. אם יש שינוי — מעדכן את הקובץ ושולח מייל ל-`kobi@workies.co.il` עם נושא `[תתל/140] שינוי בתוכנית` ותיאור בעברית של מה השתנה.
5. אם אין שינוי ויום ראשון — שולח מייל סיכום שבועי שבו לא היו שינויים.
6. בשאר הימים כשאין שינוי — יוצא בשקט.

## הפעלה

### ריצה מקומית

```bash
pip install -r requirements.txt
playwright install --with-deps chromium

export SMTP_HOST=smtp.gmail.com
export SMTP_PORT=465
export SMTP_USER=you@gmail.com
export SMTP_PASSWORD='app-password'   # Gmail App Password (לא סיסמה רגילה)
export SMTP_FROM=you@gmail.com

python monitor.py            # בדיקה + שליחה לפי הכללים
python monitor.py --dry-run  # רק להדפיס, בלי לשלוח / לשמור
python monitor.py --force-weekly  # לשלוח סיכום שבועי מיידית (לבדיקה)
```

### ריצה מתוזמנת ב-GitHub Actions

ה-workflow שב-`.github/workflows/monitor.yml` רץ אוטומטית כל יום ב-05:00 UTC (≈ 08:00 ישראל). הסקריפט מחליט:
- יום רגיל, יש שינוי → מייל "שינוי בתוכנית".
- יום רגיל, אין שינוי → יציאה שקטה.
- יום ראשון, אין שינוי → מייל סיכום שבועי.

בסוף הריצה, אם `last_state.json` השתנה, ה-workflow עושה commit ו-push.

### הגדרת Secrets ב-GitHub

בלי הסודות האלה ה-workflow לא ישלח מייל:

| Secret | ערך |
| --- | --- |
| `SMTP_HOST` | `smtp.gmail.com` |
| `SMTP_PORT` | `465` |
| `SMTP_USER` | כתובת Gmail ששולחת |
| `SMTP_PASSWORD` | [Gmail App Password](https://myaccount.google.com/apppasswords) — דורש 2FA פעיל |
| `SMTP_FROM` | (רשות) כתובת "From" אם שונה מ-`SMTP_USER` |

## מבנה

- `monitor.py` — הסקריפט הראשי (fetch + parse + diff + email).
- `last_state.json` — המצב האחרון שנשמר. בהתחלה ריק; הריצה הראשונה תמלא אותו ותשלח מייל "ריצה ראשונה".
- `.github/workflows/monitor.yml` — cron יומי + commit אוטומטי של שינויים ב-state.
- `requirements.txt` — תלויות Python.

## הערות על החילוץ

הדף הוא SPA (ריאקט) שטוען את הנתונים דרך קריאות רקע, ולכן נדרש browser מלא. הסקריפט מנסה להיות עמיד:
- סטטוס מזוהה ע"י חיפוש מילות מפתח (`סטטוס`, `מצב התוכנית`, וערכי סטטוס נפוצים).
- מסמכים מקובצים לפי הקטגוריה שמופיעה מעליהם בטקסט.
- תאריך עדכון אחרון מאותר ע"י ביטוי רגולרי (`תאריך עדכון`, `עודכן`, `עדכון אחרון`).

אם המבנה של האתר משתנה באופן שבורם את החילוץ, יש להתאים את `_find_status` / `_find_last_update` / `_group_documents_by_category` ב-`monitor.py`.
