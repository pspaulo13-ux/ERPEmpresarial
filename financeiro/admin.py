from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from .models import ContaBancaria, ContaPagar, ContaReceber, MovimentoBancario
from .services import baixar_conta_pagar, baixar_conta_receber, cancelar_conta_pagar


@admin.register(ContaBancaria)
class ContaBancariaAdmin(admin.ModelAdmin):
    list_display = (
        "nome",
        "banco",
        "tipo",
        "agencia",
        "numero_conta",
        "saldo_inicial",
        "saldo_atual",
        "padrao",
        "ativo",
    )
    list_filter = ("tipo", "padrao", "ativo")
    search_fields = ("nome", "banco", "agencia", "numero_conta")
    readonly_fields = ("saldo_atual", "criado_em", "atualizado_em")


@admin.register(MovimentoBancario)
class MovimentoBancarioAdmin(admin.ModelAdmin):
    list_display = (
        "data_movimento",
        "conta_bancaria",
        "tipo",
        "descricao",
        "documento",
        "valor",
        "conciliado",
        "conta_pagar",
        "conta_receber",
    )
    list_select_related = ("conta_bancaria", "conta_pagar", "conta_receber", "usuario")
    list_filter = ("conta_bancaria", "tipo", "conciliado", "data_movimento")
    search_fields = ("descricao", "documento", "observacao")
    date_hierarchy = "data_movimento"
    readonly_fields = ("conciliado_em", "criado_em")


@admin.register(ContaPagar)
class ContaPagarAdmin(admin.ModelAdmin):
    list_display = (
        "descricao",
        "fornecedor",
        "nota_fiscal_entrada",
        "conta_contabil",
        "parcela_label",
        "data_vencimento",
        "data_pagamento_programado",
        "forma_pagamento",
        "valor",
        "recorrente",
        "pago_a_vista",
        "status",
        "data_pagamento",
    )
    list_select_related = ("fornecedor", "nota_fiscal_entrada", "conta_contabil", "usuario")
    list_filter = (
        "status",
        "recorrente",
        "pago_a_vista",
        "categoria",
        "forma_pagamento",
        "data_vencimento",
    )
    search_fields = (
        "descricao",
        "documento_referencia",
        "fornecedor__nome",
        "observacao",
    )
    autocomplete_fields = ("fornecedor", "conta_contabil")
    date_hierarchy = "data_vencimento"
    readonly_fields = ("nota_fiscal_entrada", "usuario", "criado_em", "atualizado_em")
    actions = ("acao_baixar_contas", "acao_cancelar_contas")
    fieldsets = (
        (
            "Lançamento",
            {
                "fields": (
                    "descricao",
                    "fornecedor",
                    "nota_fiscal_entrada",
                    "categoria",
                    "conta_contabil",
                    "documento_referencia",
                )
            },
        ),
        (
            "Pagamento e Vencimento",
            {
                "fields": (
                    "valor",
                    "numero_parcela",
                    "total_parcelas",
                    "forma_pagamento",
                    "data_emissao",
                    "data_vencimento",
                    "data_pagamento_programado",
                    "data_pagamento",
                    "recorrente",
                    "pago_a_vista",
                    "status",
                )
            },
        ),
        (
            "Controle",
            {
                "fields": ("observacao", "usuario", "criado_em", "atualizado_em"),
            },
        ),
    )

    def save_model(self, request, obj, form, change):
        if not change and obj.usuario_id is None:
            obj.usuario = request.user
        super().save_model(request, obj, form, change)

    @admin.action(description="Dar baixa (marcar como paga)")
    def acao_baixar_contas(self, request, queryset):
        pagas = 0
        for conta in queryset.order_by("id"):
            try:
                baixar_conta_pagar(conta, usuario=request.user)
                pagas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Conta #{conta.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if pagas:
            self.message_user(
                request,
                f"{pagas} conta(s) marcada(s) como paga(s).",
                level=messages.SUCCESS,
            )

    @admin.action(description="Cancelar contas selecionadas")
    def acao_cancelar_contas(self, request, queryset):
        canceladas = 0
        for conta in queryset.order_by("id"):
            try:
                cancelar_conta_pagar(conta, usuario=request.user)
                canceladas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Conta #{conta.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if canceladas:
            self.message_user(
                request,
                f"{canceladas} conta(s) cancelada(s).",
                level=messages.SUCCESS,
            )


@admin.register(ContaReceber)
class ContaReceberAdmin(admin.ModelAdmin):
    list_display = (
        "descricao",
        "cliente",
        "venda",
        "data_vencimento",
        "forma_pagamento",
        "valor",
        "recebido_a_vista",
        "status",
        "data_recebimento",
    )
    list_select_related = ("cliente", "venda", "usuario")
    list_filter = ("status", "recebido_a_vista", "forma_pagamento", "data_vencimento")
    search_fields = ("descricao", "documento_referencia", "cliente__nome")
    autocomplete_fields = ("cliente", "conta_contabil")
    date_hierarchy = "data_vencimento"
    readonly_fields = ("venda", "usuario", "criado_em", "atualizado_em")
    actions = ("acao_baixar_contas_receber",)

    @admin.action(description="Dar baixa (marcar como recebida)")
    def acao_baixar_contas_receber(self, request, queryset):
        recebidas = 0
        for conta in queryset.order_by("id"):
            try:
                baixar_conta_receber(conta, usuario=request.user)
                recebidas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Conta a receber #{conta.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if recebidas:
            self.message_user(
                request,
                f"{recebidas} conta(s) a receber marcada(s) como recebida(s).",
                level=messages.SUCCESS,
            )
