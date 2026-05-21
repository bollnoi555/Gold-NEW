# โปรแกรมดูราคาทองและแจ้งเตือนบน Telegram

บอทนี้ใช้ดูราคาทองผ่าน Yahoo Finance และส่งอัปเดตทุก 5 นาทีตอนตลาดเปิด พร้อมวิเคราะห์แนวโน้มขึ้น/ลงแบบสั้น ๆ

## ติดตั้ง

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

ถ้าเครื่องยังไม่มี Python ให้ติดตั้งจาก [python.org](https://www.python.org/downloads/) แล้วเปิด PowerShell ใหม่อีกครั้ง

## ตั้งค่า Telegram Bot

1. เปิด Telegram แล้วคุยกับ `@BotFather`
2. ใช้คำสั่ง `/newbot`
3. คัดลอก token ที่ได้
4. คัดลอกไฟล์ตัวอย่างเป็น `.env`:

```powershell
Copy-Item .env.example .env
```

5. เปิดไฟล์ `.env` แล้วใส่ token:

```text
TELEGRAM_BOT_TOKEN=ใส่_token_ของคุณ
AUTO_CHECK_INTERVAL_SECONDS=300
GOLD_SYMBOL=GC=F
GOLD_NAME=Gold Futures
LOCAL_TIMEZONE=Asia/Bangkok
SUBSCRIBERS_FILE=gold_subscribers.json
```

## รันบอท

```powershell
python bot.py
```

## คำสั่งใน Telegram

```text
/start
/gold
/gold_on
/gold_off
/status
/price GC=F
```

## การทำงาน

- `/gold` ดูราคาทองล่าสุดพร้อมวิเคราะห์ ไม่ว่าตลาดเปิดหรือปิด
- `/gold_on` ให้บอทส่งอัปเดตอัตโนมัติทุก 5 นาทีเฉพาะตอนตลาดเปิด
- `/gold_off` หยุดรับอัปเดตอัตโนมัติ
- ค่าเริ่มต้นใช้ `GC=F` หรือ Gold Futures จาก Yahoo Finance
- หากต้องการเปลี่ยนเป็นสัญลักษณ์อื่น ให้แก้ `GOLD_SYMBOL` ในไฟล์ `.env`

หมายเหตุ: การวิเคราะห์เป็นการประเมินจากเส้นเฉลี่ย โมเมนตัม และ RSI แบบง่าย ๆ ไม่ใช่คำแนะนำลงทุน
