from django.contrib import admin
from .models import Cliente, Fornecedor


@admin.register(Cliente, Fornecedor)
class ParceiroAdmin(admin.ModelAdmin):
    list_display = ("nome", "documento", "telefone", "cidade", "ativo")
    search_fields = ("nome", "documento", "email")
    list_filter = ("ativo", "estado")
