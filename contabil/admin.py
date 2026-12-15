from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from .models import ContaContabil, LancamentoContabil, PartidaContabil
from .services import estornar_lancamento


@admin.register(ContaContabil)
class ContaContabilAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nome", "tipo", "natureza", "grupo_dre", "aceita_lancamento", "ativo")
    list_filter = ("tipo", "natureza", "grupo_dre", "ativo")
    search_fields = ("codigo", "nome")


class PartidaContabilInline(admin.TabularInline):
    model = PartidaContabil
    extra = 0
    readonly_fields = ("conta", "tipo", "valor")

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LancamentoContabil)
class LancamentoContabilAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "data_competencia",
        "origem",
        "historico",
        "documento_referencia",
        "mostrar_valor",
        "mostrar_estornado",
        "usuario",
    )
    list_select_related = ("usuario", "estorno")
    list_filter = ("origem", "data_competencia")
    search_fields = ("historico", "documento_referencia")
    date_hierarchy = "data_competencia"
    inlines = (PartidaContabilInline,)
    actions = ("acao_estornar_lancamentos",)

    @admin.display(description="Valor")
    def mostrar_valor(self, obj):
        return f"R$ {obj.total_debitos:.2f}"

    @admin.display(boolean=True, description="Estornado")
    def mostrar_estornado(self, obj):
        return obj.foi_estornado

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Estornar lançamentos selecionados")
    def acao_estornar_lancamentos(self, request, queryset):
        estornados = 0
        for lanc in queryset.order_by("id"):
            try:
                estornar_lancamento(lanc, usuario=request.user)
                estornados += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Lançamento #{lanc.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if estornados:
            self.message_user(
                request,
                f"{estornados} lançamento(s) estornado(s) com sucesso.",
                level=messages.SUCCESS,
            )
