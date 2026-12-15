from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="vendas:nova", permanent=False)),
    path("ponto/", RedirectView.as_view(pattern_name="rh:app_ponto_home", permanent=False)),
    path("admin/", admin.site.urls),
    path("contas/", include("django.contrib.auth.urls")),
    path("compras/", include("compras.urls")),
    path("vendas/", include("vendas.urls")),
    path("financeiro/", include("financeiro.urls")),
    path("contabil/", include("contabil.urls")),
    path("rh/", include("rh.urls")),
]
