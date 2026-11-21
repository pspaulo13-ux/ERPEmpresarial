from django.db import models


class Parceiro(models.Model):
    nome = models.CharField("Nome / Razão social", max_length=200)
    documento = models.CharField("CPF/CNPJ", max_length=18, blank=True)
    telefone = models.CharField(max_length=20, blank=True)
    email = models.EmailField("E-mail", blank=True)
    endereco = models.CharField("Endereço", max_length=255, blank=True)
    cidade = models.CharField(max_length=100, blank=True)
    estado = models.CharField("UF", max_length=2, blank=True)
    cep = models.CharField("CEP", max_length=9, blank=True)
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Cliente(Parceiro):
    class Meta(Parceiro.Meta):
        verbose_name = "cliente"
        verbose_name_plural = "clientes"


class Fornecedor(Parceiro):
    class Meta(Parceiro.Meta):
        verbose_name = "fornecedor"
        verbose_name_plural = "fornecedores"
