"""Django admin (/admin/, staff only): every model, for the rare edits the app
pages do not cover (instruments, splits, tax rates, rules…).
"""

from django.contrib import admin

from .models import (Account, Category, FxRate, ImportBatch, ImportLine, Profile, Rule,
                     Transaction)


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ["name", "kind", "currency", "owner", "visibility", "is_active"]
    list_filter = ["visibility", "owner", "kind", "currency"]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name_en", "name_it", "name_th", "parent", "counts_as_spending"]
    list_filter = ["parent", "counts_as_spending", "is_internal_transfer", "is_trading"]
    search_fields = ["name_en", "name_it", "name_th"]


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ["date", "account", "amount", "original_amount", "original_currency",
                    "amount_is_estimated", "category", "description", "created_by"]
    list_filter = ["account", "amount_is_estimated", "category"]
    search_fields = ["description"]
    date_hierarchy = "date"


@admin.register(FxRate)
class FxRateAdmin(admin.ModelAdmin):
    list_display = ["date", "base", "quote", "rate"]
    list_filter = ["base", "quote"]


admin.site.register(Profile)


@admin.register(Rule)
class RuleAdmin(admin.ModelAdmin):
    list_display = ["pattern", "category", "account", "priority"]
    list_editable = ["priority"]
    search_fields = ["pattern"]


class ImportLineInline(admin.TabularInline):
    model = ImportLine
    extra = 0
    fields = ["date", "amount", "description", "action", "category"]
    readonly_fields = fields


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = ["account", "period_start", "period_end", "status", "filename",
                    "created_by", "created_at"]
    list_filter = ["account", "status"]
    inlines = [ImportLineInline]


from .models import Asset, CapitalGainEntry, Instrument, Price, Split, TaxRate, Trade  # noqa: E402


@admin.register(Instrument)
class InstrumentAdmin(admin.ModelAdmin):
    list_display = ["name", "symbol", "kind", "currency", "multiplier", "default_margin",
                    "price_symbol"]


@admin.register(Trade)
class TradeAdmin(admin.ModelAdmin):
    list_display = ["date", "instrument", "side", "quantity", "price", "fx_rate",
                    "counter_value_eur", "margin_pct", "paired", "closed_on", "account"]
    list_filter = ["instrument", "side", "paired", "account"]
    date_hierarchy = "date"


@admin.register(Split)
class SplitAdmin(admin.ModelAdmin):
    list_display = ["instrument", "date", "ratio"]


@admin.register(Price)
class PriceAdmin(admin.ModelAdmin):
    list_display = ["instrument", "date", "close"]
    list_filter = ["instrument"]
    date_hierarchy = "date"


@admin.register(TaxRate)
class TaxRateAdmin(admin.ModelAdmin):
    list_display = ["valid_from", "country", "rate"]


@admin.register(CapitalGainEntry)
class CapitalGainEntryAdmin(admin.ModelAdmin):
    list_display = ["date", "account", "taxable", "losses_used", "tax", "losses_left"]
    date_hierarchy = "date"


@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = ["name", "owner", "visibility", "purchase_date", "price", "currency",
                    "first_year_rate", "yearly_rate", "sold_on"]
