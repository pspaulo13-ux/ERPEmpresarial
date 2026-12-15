from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from .models import (
    BatidaPonto,
    CredencialBiometrica,
    FolhaPonto,
    Funcionario,
    LancamentoRH,
    LocalTrabalho,
    RegistroPonto,
)
from .services import cancelar_lancamento_rh, confirmar_lancamento_rh


class FuncionarioAdminForm(forms.ModelForm):
    nova_senha_app = forms.CharField(
        label="Senha de acesso ao App Meu Ponto",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Crie ou redefina a senha de acesso ao App (mínimo 4 caracteres). Deixe em branco para manter a atual.",
    )
    confirmar_senha_app = forms.CharField(
        label="Confirmar senha do App",
        required=False,
        widget=forms.PasswordInput(render_value=False),
    )

    class Meta:
        model = Funcionario
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        s1 = (cleaned.get("nova_senha_app") or "").strip()
        s2 = (cleaned.get("confirmar_senha_app") or "").strip()
        if s1 or s2:
            if s1 != s2:
                self.add_error("confirmar_senha_app", "As senhas informadas não conferem.")
            elif len(s1) < 4:
                self.add_error(
                    "nova_senha_app",
                    "A senha de acesso ao App deve ter pelo menos 4 caracteres.",
                )
        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        nova = (self.cleaned_data.get("nova_senha_app") or "").strip()
        if nova:
            obj.definir_senha_app(nova)
        if commit:
            obj.save()
        return obj


@admin.register(Funcionario)
class FuncionarioAdmin(admin.ModelAdmin):
    form = FuncionarioAdminForm
    list_display = (
        "nome",
        "cpf",
        "cargo",
        "setor",
        "salario_base",
        "horario_formatado",
        "possui_senha_app",
        "data_admissao",
        "ativo",
    )
    list_filter = ("ativo", "setor")
    search_fields = ("nome", "cpf", "cargo", "email")
    fieldsets = (
        (
            "Identificação e Acesso ao App",
            {
                "fields": (
                    "nome",
                    "cpf",
                    "telefone",
                    "email",
                    "chave_pix",
                    "pin_ponto",
                    "nova_senha_app",
                    "confirmar_senha_app",
                ),
            },
        ),
        (
            "Cargo, Setor e Remuneração",
            {
                "fields": ("cargo", "setor", "salario_base", "data_admissao", "data_demissao"),
            },
        ),
        (
            "Jornada / Horário de Trabalho",
            {
                "fields": (
                    "horario_entrada",
                    "horario_saida",
                    "carga_horaria_semanal",
                    "escala_trabalho",
                ),
            },
        ),
        (
            "Controle",
            {
                "fields": ("ativo",),
            },
        ),
    )


@admin.register(LancamentoRH)
class LancamentoRHAdmin(admin.ModelAdmin):
    list_display = (
        "competencia_label",
        "funcionario",
        "tipo",
        "valor_bruto",
        "acrescimos",
        "descontos",
        "valor_liquido",
        "data_vencimento",
        "status",
        "conta_pagar",
    )
    list_select_related = ("funcionario", "conta_pagar", "usuario")
    list_filter = ("status", "tipo", "competencia_ano", "competencia_mes", "funcionario__setor")
    search_fields = ("funcionario__nome", "funcionario__cpf", "observacao")
    autocomplete_fields = ("funcionario",)
    readonly_fields = ("valor_liquido", "status", "conta_pagar", "usuario", "criado_em", "atualizado_em")
    actions = ("acao_confirmar_lancamentos", "acao_cancelar_lancamentos")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.usuario = request.user
        super().save_model(request, obj, form, change)

    @admin.action(description="Confirmar lançamentos (gerar Contas a Pagar e DRE)")
    def acao_confirmar_lancamentos(self, request, queryset):
        confirmados = 0
        for lanc in queryset.order_by("id"):
            try:
                confirmar_lancamento_rh(lanc, usuario=request.user)
                confirmados += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"RH #{lanc.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if confirmados:
            self.message_user(
                request,
                f"{confirmados} lançamento(s) de RH confirmado(s) no Financeiro e DRE.",
                level=messages.SUCCESS,
            )

    @admin.action(description="Cancelar lançamentos selecionados (estornar Financeiro e DRE)")
    def acao_cancelar_lancamentos(self, request, queryset):
        cancelados = 0
        for lanc in queryset.order_by("id"):
            try:
                cancelar_lancamento_rh(lanc, usuario=request.user)
                cancelados += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"RH #{lanc.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if cancelados:
            self.message_user(
                request,
                f"{cancelados} lançamento(s) de RH cancelado(s).",
                level=messages.SUCCESS,
            )


class RegistroPontoInline(admin.TabularInline):
    model = RegistroPonto
    extra = 0
    readonly_fields = ("horas_dia",)


@admin.register(FolhaPonto)
class FolhaPontoAdmin(admin.ModelAdmin):
    list_display = (
        "competencia_label",
        "funcionario",
        "horas_trabalhadas",
        "horas_previstas",
        "horas_extras_50",
        "horas_extras_100",
        "horas_falta",
        "valor_hora",
        "valor_total_apurado",
        "status",
    )
    list_select_related = ("funcionario", "lancamento_folha", "lancamento_fgts")
    list_filter = ("status", "competencia_ano", "competencia_mes", "funcionario__setor")
    search_fields = ("funcionario__nome", "funcionario__cpf")
    readonly_fields = (
        "salario_base_referencia",
        "valor_hora",
        "valor_salario_horas",
        "valor_extras",
        "valor_descontos_falta",
        "valor_total_apurado",
        "status",
        "lancamento_folha",
        "lancamento_fgts",
    )
    inlines = (RegistroPontoInline,)


@admin.register(LocalTrabalho)
class LocalTrabalhoAdmin(admin.ModelAdmin):
    list_display = (
        "nome",
        "latitude",
        "longitude",
        "raio_metros",
        "exigir_selfie",
        "ativo",
    )
    list_filter = ("ativo", "exigir_selfie")
    search_fields = ("nome", "endereco")


@admin.register(BatidaPonto)
class BatidaPontoAdmin(admin.ModelAdmin):
    list_display = (
        "nsr_formatado",
        "data_hora",
        "funcionario",
        "tipo",
        "metodo_validacao",
        "local_trabalho",
        "distancia_empresa_metros",
        "confianca_biometria",
        "codigo_autenticacao",
        "ip_origem",
    )
    list_select_related = ("funcionario", "registro_ponto", "local_trabalho")
    list_filter = ("tipo", "metodo_validacao", "local_trabalho", "funcionario__setor", "data_hora")
    search_fields = ("funcionario__nome", "funcionario__cpf", "codigo_autenticacao")
    date_hierarchy = "data_hora"
    readonly_fields = (
        "funcionario",
        "tipo",
        "metodo_validacao",
        "local_trabalho",
        "latitude",
        "longitude",
        "precisao_gps_metros",
        "distancia_empresa_metros",
        "confianca_biometria",
        "data_hora",
        "codigo_autenticacao",
        "ip_origem",
        "observacao",
        "registro_ponto",
        "criado_em",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CredencialBiometrica)
class CredencialBiometricaAdmin(admin.ModelAdmin):
    list_display = (
        "funcionario",
        "tipo",
        "nome_dispositivo",
        "ativo",
        "contador_assinaturas",
        "ultimo_uso_em",
        "criado_em",
    )
    list_select_related = ("funcionario",)
    list_filter = ("tipo", "ativo", "funcionario__setor")
    search_fields = ("funcionario__nome", "funcionario__cpf", "nome_dispositivo", "credential_id")
    readonly_fields = ("contador_assinaturas", "ultimo_uso_em", "criado_em")
