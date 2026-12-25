"""Create the categories of the Sheets (Validation list › Categories), in
English, Italian and Thai.

Safe to run more than once: names, icons and flags are updated, nothing is
deleted.

How the flags reproduce the "Inputs Recap" of the Sheets:
- Banks › Transfer between own accounts (Giroconto) is the transfer between own
  accounts: not spending, not income (the Recap did not count them).
- Trading is left out of spending and income (the Recap did not count it).
- Everything else is counted; Work is income.
"""

from django.core.management.base import BaseCommand

from ledger.models import Category
from ledger.transfers import transfer_category

# name_en, name_it, name_th, icon, counts_as_spending, internal_transfer, trading
PRIMARY = [
    ("Food", "Cibo", "อาหาร", "🍜", True, False, False),
    ("Transportation", "Trasporti", "การเดินทาง", "🚗", True, False, False),
    ("House", "Casa", "บ้าน", "🏠", True, False, False),
    ("Personal", "Personale", "ส่วนตัว", "👤", True, False, False),
    ("Shopping", "Acquisti", "ช้อปปิ้ง", "🛍️", True, False, False),
    ("Entertainment", "Svago", "ความบันเทิง", "🎮", True, False, False),
    ("Out", "Uscite", "เที่ยวกลางคืน", "🍻", True, False, False),
    ("Clothing", "Abbigliamento", "เสื้อผ้า", "👕", True, False, False),
    ("Medical/Healthcare", "Salute", "สุขภาพ", "💊", True, False, False),
    ("Insurance", "Assicurazioni", "ประกันภัย", "🛡️", True, False, False),
    ("Gifts/Donations", "Regali/Donazioni", "ของขวัญ/บริจาค", "🎁", True, False, False),
    ("State", "Stato", "ภาษีและค่าธรรมเนียมรัฐ", "🏛️", True, False, False),
    ("Work", "Lavoro", "งาน", "💼", False, False, False),
    ("Banks", "Banche", "ธนาคาร", "🏦", True, False, False),
    ("Trading", "Trading", "การลงทุน", "📈", False, False, True),
    ("Retirement", "Pensione", "เกษียณ", "🌴", False, False, False),
]

# primary name_en -> [(name_en, name_it, name_th)]
SECONDARY = {
    "Entertainment": [
        ("FPV drone", "Drone FPV", "โดรน FPV"),
        ("Drone", "Drone", "โดรน"),
        ("Subscriptions (Netflix, Amazon, Hulu, etc.)", "Abbonamenti (Netflix, Amazon…)",
         "ค่าสมาชิก (Netflix, Amazon ฯลฯ)"),
        ("Vacations", "Vacanze", "ท่องเที่ยว"),
        ("Games", "Giochi", "เกม"),
        ("Concerts", "Concerti", "คอนเสิร์ต"),
        ("Tech gear", "Tecnologia", "อุปกรณ์ไอที"),
        ("Personal project", "Progetti personali", "โปรเจกต์ส่วนตัว"),
        ("Hobbies", "Hobby", "งานอดิเรก"),
    ],
    "Personal": [
        ("Sport", "Sport", "กีฬา"),
        ("Website", "Sito web", "เว็บไซต์"),
        ("SIM", "SIM", "ซิมโทรศัพท์"),
        ("Course", "Corsi", "คอร์สเรียน"),
        ("Shopping", "Shopping", "ช้อปปิ้ง"),
        ("Barber", "Barbiere", "ตัดผม"),
        ("Clothes", "Vestiti", "เสื้อผ้า"),
    ],
    "Food": [
        ("Groceries", "Spesa", "ซื้อของเข้าบ้าน"),
        ("Restaurants", "Ristoranti", "ร้านอาหาร"),
        ("Fast food", "Fast food", "ฟาสต์ฟู้ด"),
        ("Bakery", "Panetteria", "เบเกอรี่"),
    ],
    "Transportation": [
        ("Car payment", "Rata auto", "ค่างวดรถ"),
        ("Car Insurance", "Assicurazione auto", "ประกันรถ"),
        ("Gas", "Carburante", "น้ำมันรถ"),
        ("Tires", "Pneumatici", "ยางรถ"),
        ("Maintenance and oil changes", "Manutenzione e tagliandi",
         "ซ่อมบำรุงและเปลี่ยนน้ำมันเครื่อง"),
        ("Parking fees", "Parcheggi", "ค่าจอดรถ"),
        ("Fine", "Multe", "ค่าปรับ"),
        ("Public transportation", "Mezzi pubblici", "ขนส่งสาธารณะ"),
        ("Car Tax", "Bollo auto", "ภาษีรถ"),
        ("Car Rental", "Noleggio auto", "เช่ารถ"),
    ],
    "Gifts/Donations": [
        ("Birthday", "Compleanni", "วันเกิด"),
        ("Anniversary", "Anniversari", "วันครบรอบ"),
        ("Wedding", "Matrimoni", "งานแต่งงาน"),
        ("Christmas", "Natale", "คริสต์มาส"),
        ("Special occasion", "Occasioni speciali", "โอกาสพิเศษ"),
        ("Partner", "Partner", "แฟน"),
    ],
    "Insurance": [("Auto insurance", "Assicurazione auto", "ประกันรถยนต์")],
    "Medical/Healthcare": [
        ("Doctor", "Medico", "หมอ"),
        ("Dentist", "Dentista", "ทันตแพทย์"),
        ("Pharmacy", "Farmacia", "ร้านขายยา"),
        ("Health Insurance", "Assicurazione sanitaria", "ประกันสุขภาพ"),
    ],
    "Retirement": [("Investing", "Investimenti", "การลงทุน")],
    "Banks": [
        ("Fees", "Commissioni", "ค่าธรรมเนียม"),
        ("Withdraw", "Prelievi", "ถอนเงินสด"),
        ("Deposit", "Depositi", "ฝากเงิน"),
        ("Transfer between own accounts", "Giroconto", "โอนระหว่างบัญชีตัวเอง"),
        ("Dossier", "Dossier titoli", "ค่าบัญชีหลักทรัพย์"),
        ("Currency exchange", "Cambio valuta", "แลกเงิน"),
        ("Loan", "Prestiti", "เงินกู้"),
        ("Loan refund", "Rimborso prestiti", "คืนเงินกู้"),
        ("Debt", "Debiti", "หนี้"),
    ],
    "Out": [("Bar", "Bar", "บาร์"), ("Disco", "Discoteca", "ผับ")],
    "Trading": [
        ("Withdraw", "Prelievi", "ถอนเงิน"),
        ("Deposit", "Versamenti", "ฝากเงิน"),
        ("Guarantee margin", "Margine di garanzia", "เงินประกันมาร์จิ้น"),
        ("Variation margin", "Margine di variazione", "ส่วนต่างมาร์จิ้น"),
        ("Dividends", "Dividendi", "เงินปันผล"),
        ("Charges", "Costi", "ค่าใช้จ่าย"),
        ("Capital gain", "Plusvalenze", "กำไรจากการลงทุน"),
    ],
    "House": [
        ("Tools", "Attrezzi", "เครื่องมือ"),
        ("Internet", "Internet", "อินเทอร์เน็ต"),
        ("Rent", "Affitto", "ค่าเช่า"),
        ("Bill", "Bollette", "ค่าน้ำค่าไฟ"),
        ("Furniture", "Mobili", "เฟอร์นิเจอร์"),
        ("Home Insurance", "Assicurazione casa", "ประกันบ้าน"),
        ("Home Fees", "Spese condominiali", "ค่าส่วนกลาง"),
        ("Pet", "Animali", "สัตว์เลี้ยง"),
    ],
    "Shopping": [("For others", "Per altri", "ซื้อให้คนอื่น")],
    "State": [("Fine", "Multe", "ค่าปรับ")],
    "Work": [
        ("Salary", "Stipendio", "เงินเดือน"),
        ("TFR", "TFR", "เงินชดเชย TFR"),
        ("Holidays", "Ferie", "ค่าวันหยุด"),
        ("Thirteenth", "Tredicesima", "เงินเดือนเดือนที่ 13"),
        ("Bonus", "Bonus", "โบนัส"),
        ("Fourteenth", "Quattordicesima", "เงินเดือนเดือนที่ 14"),
        ("NASPI", "NASpI", "เงินช่วยเหลือคนว่างงาน NASpI"),
        ("Taxes", "Tasse", "ภาษี"),
    ],
}

# Secondary categories that are transfers between own accounts.
INTERNAL = {("Banks", "Transfer between own accounts")}


def seed():
    """Create / update all categories. Returns the number of new ones."""
    created = 0
    primaries = {}
    for en, it, th, icon, spending, transfer, trading in PRIMARY:
        cat, new = Category.objects.update_or_create(
            parent=None, name_en=en,
            defaults=dict(name_it=it, name_th=th, icon=icon, counts_as_spending=spending,
                          is_internal_transfer=transfer, is_trading=trading))
        primaries[en] = cat
        created += new
    for parent_en, children in SECONDARY.items():
        parent = primaries[parent_en]
        for en, it, th in children:
            internal = (parent_en, en) in INTERNAL
            _, new = Category.objects.update_or_create(
                parent=parent, name_en=en,
                defaults=dict(name_it=it, name_th=th,
                              counts_as_spending=parent.counts_as_spending and not internal,
                              is_internal_transfer=internal))
            created += new
    transfer_category()     # Banks › Giroconto (the one above)
    return created


class Command(BaseCommand):
    help = "Create the categories (idempotent)."

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS(f"{seed()} new categories."))
