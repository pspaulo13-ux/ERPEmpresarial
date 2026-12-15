from django.urls import path

from . import app_ponto_views, views

app_name = "rh"

urlpatterns = [
    path("", views.lista_funcionarios, name="index"),
    path("funcionarios/", views.lista_funcionarios, name="funcionarios"),
    path(
        "funcionarios/<int:pk>/editar/",
        views.editar_funcionario,
        name="editar_funcionario",
    ),
    path("lancamentos/", views.lista_lancamentos_rh, name="lancamentos"),
    path(
        "lancamentos/<int:pk>/cancelar/",
        views.cancelar_lancamento_rh_view,
        name="cancelar_lancamento",
    ),
    path("ponto/", views.lista_folhas_ponto, name="ponto_lista"),
    path("ponto/<int:pk>/", views.detalhe_folha_ponto, name="ponto_detalhe"),
    path("relogio/", views.relogio_ponto_view, name="relogio"),
    path("biometria/", views.biometria_usb_view, name="biometria"),
    path(
        "biometria/<int:pk>/excluir/",
        views.excluir_credencial_biometrica_view,
        name="excluir_biometria",
    ),
    path(
        "biometria/webauthn/cadastro/iniciar/",
        views.webauthn_cadastro_iniciar,
        name="webauthn_cadastro_iniciar",
    ),
    path(
        "biometria/webauthn/cadastro/finalizar/",
        views.webauthn_cadastro_finalizar,
        name="webauthn_cadastro_finalizar",
    ),
    path(
        "biometria/webauthn/autenticar/iniciar/",
        views.webauthn_autenticar_iniciar,
        name="webauthn_autenticar_iniciar",
    ),
    path(
        "biometria/webauthn/autenticar/finalizar/",
        views.webauthn_autenticar_finalizar,
        name="webauthn_autenticar_finalizar",
    ),
    path(
        "biometria/facial/cadastrar/",
        views.facial_cadastrar_view,
        name="facial_cadastrar",
    ),
    path(
        "biometria/facial/autenticar/",
        views.facial_autenticar_view,
        name="facial_autenticar",
    ),
    path(
        "api/ponto/biometria/",
        views.api_ponto_biometria_usb,
        name="api_ponto_biometria",
    ),
    # Locais da empresa (Geofencing GPS)
    path("locais/", app_ponto_views.locais_trabalho_view, name="locais"),
    path(
        "locais/<int:pk>/excluir/",
        app_ponto_views.excluir_local_trabalho_view,
        name="excluir_local",
    ),
    # App Web Instalável (PWA) do Funcionário — Meu Ponto
    path(
        "app-ponto/manifest.webmanifest",
        app_ponto_views.app_ponto_manifest,
        name="app_ponto_manifest",
    ),
    path(
        "app-ponto/sw.js",
        app_ponto_views.app_ponto_sw,
        name="app_ponto_sw",
    ),
    path(
        "app-ponto/icon.svg",
        app_ponto_views.app_ponto_icon,
        name="app_ponto_icon",
    ),
    path(
        "app-ponto/entrar/",
        app_ponto_views.app_ponto_login,
        name="app_ponto_login",
    ),
    path(
        "app-ponto/sair/",
        app_ponto_views.app_ponto_logout,
        name="app_ponto_logout",
    ),
    path(
        "app-ponto/",
        app_ponto_views.app_ponto_home,
        name="app_ponto_home",
    ),
    path(
        "app-ponto/bater/",
        app_ponto_views.app_ponto_bater,
        name="app_ponto_bater",
    ),
    path(
        "app-ponto/comprovantes/",
        app_ponto_views.app_ponto_comprovantes,
        name="app_ponto_comprovantes",
    ),
    path(
        "app-ponto/comprovantes/<int:pk>/",
        app_ponto_views.app_ponto_comprovante_detalhe,
        name="app_ponto_comprovante_detalhe",
    ),
    path(
        "app-ponto/folha/",
        app_ponto_views.app_ponto_folha,
        name="app_ponto_folha",
    ),
]
