from django.urls import path

from . import views

app_name = "contabil"

urlpatterns = [
    path("", views.dre_view, name="index"),
    path("dre/", views.dre_view, name="dre"),
    path("lancamentos/", views.lista_lancamentos, name="lancamentos"),
    path("lancamentos/novo/", views.novo_lancamento, name="novo_lancamento"),
    path(
        "lancamentos/<int:pk>/estornar/",
        views.estornar_lancamento_view,
        name="estornar_lancamento",
    ),
    path("plano-contas/", views.plano_contas, name="plano_contas"),
]
