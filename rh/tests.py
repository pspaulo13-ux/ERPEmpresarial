import base64
import json
import os
import struct
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from contabil.services import (
    COD_DECIMO_TERCEIRO_FERIAS,
    COD_ENCARGOS_FGTS_INSS,
    COD_SALARIOS_ADM,
    COD_SALARIOS_OPERACIONAL,
    gerar_dre_mensal,
)
from financeiro.models import ContaPagar

from .models import (
    BatidaPonto,
    CredencialBiometrica,
    FolhaPonto,
    Funcionario,
    LancamentoRH,
    LocalTrabalho,
)
from .services import registrar_batida_ponto

User = get_user_model()


class RhFinanceiroDreIntegracaoTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_superuser(
            username="rh_gestor",
            email="rh@example.com",
            password="senha-segura-123",
        )
        self.client.force_login(self.usuario)

    def test_cadastro_funcionarios_folha_fgts_13_e_reflexo_por_setor_na_dre(self):
        # 1. Cadastra 1 funcionário Administrativo e 1 Operacional pela tela /rh/funcionarios/
        resp1 = self.client.post(
            reverse("rh:funcionarios"),
            {
                "nome": "Beatriz Mendes",
                "cpf": "111.222.333-44",
                "cargo": "Analista Administrativo",
                "setor": Funcionario.SetorEmpresa.ADMINISTRATIVO,
                "salario_base": "3000.00",
                "horario_entrada": "08:00",
                "horario_saida": "17:00",
                "carga_horaria_semanal": "44",
                "escala_trabalho": "Seg a Sex",
                "data_admissao": "2026-01-10",
                "chave_pix": "11122233344",
                "senha_app": "beatriz2027",
                "confirmar_senha_app": "beatriz2027",
            },
        )
        self.assertEqual(resp1.status_code, 302)

        resp2 = self.client.post(
            reverse("rh:funcionarios"),
            {
                "nome": "Lucas Pereira",
                "cpf": "555.666.777-88",
                "cargo": "Operador de Caixa",
                "setor": Funcionario.SetorEmpresa.OPERACIONAL,
                "salario_base": "2000.00",
                "horario_entrada": "09:00",
                "horario_saida": "18:00",
                "carga_horaria_semanal": "44",
                "escala_trabalho": "Escala 6x1",
                "data_admissao": "2026-02-01",
                "senha_app": "lucas2027",
                "confirmar_senha_app": "lucas2027",
            },
        )
        self.assertEqual(resp2.status_code, 302)

        func_adm = Funcionario.objects.get(cpf="111.222.333-44")
        func_op = Funcionario.objects.get(cpf="555.666.777-88")
        self.assertTrue(func_adm.possui_senha_app)
        self.assertNotEqual(func_adm.senha_app, "beatriz2027")
        self.assertTrue(func_adm.verificar_senha_app("beatriz2027"))
        self.assertEqual(func_adm.horario_formatado, "08:00 às 17:00 (44h/sem)")
        self.assertEqual(func_adm.fgts_mensal_estimado, Decimal("240.00"))
        self.assertEqual(func_op.fgts_mensal_estimado, Decimal("160.00"))

        # 2. Gera Folha + FGTS em lote para Março/2027
        resp_folha = self.client.post(
            reverse("rh:lancamentos"),
            {
                "acao": "lote_folha",
                "ano": "2027",
                "mes": "3",
                "vencimento_folha": "2027-04-05",
                "incluir_fgts": "on",
                "vencimento_fgts": "2027-04-20",
                "forma_pagamento": ContaPagar.FormaPagamento.PIX,
            },
        )
        self.assertEqual(resp_folha.status_code, 302)

        self.assertEqual(LancamentoRH.objects.count(), 4)
        self.assertEqual(
            ContaPagar.objects.filter(categoria=ContaPagar.CategoriaDespesa.RH).count(),
            4,
        )

        # Confere na DRE de Março/2027 a desagregação: Adm (3000), Operacional (2000), FGTS (400) = 5400
        dre_mar = gerar_dre_mensal(2027, 3)
        self.assertEqual(dre_mar["despesas_operacionais"], Decimal("5400.00"))
        itens_por_cod = {
            item["codigo"]: item["valor"]
            for item in dre_mar["despesas_operacionais_itens"]
        }
        self.assertEqual(itens_por_cod[COD_SALARIOS_ADM], Decimal("3000.00"))
        self.assertEqual(itens_por_cod[COD_SALARIOS_OPERACIONAL], Decimal("2000.00"))
        self.assertEqual(itens_por_cod[COD_ENCARGOS_FGTS_INSS], Decimal("400.00"))

        # 3. Gera 13º Salário (1ª parcela 50%) em Novembro/2027 -> R$ 1500 + R$ 1000 = R$ 2500
        resp_13 = self.client.post(
            reverse("rh:lancamentos"),
            {
                "acao": "lote_13",
                "ano": "2027",
                "mes": "11",
                "percentual": "50",
                "vencimento_13": "2027-11-30",
                "forma_pagamento": ContaPagar.FormaPagamento.PIX,
                "descricao_parcela": "13º Salário - 1ª Parcela",
            },
        )
        self.assertEqual(resp_13.status_code, 302)

        dre_nov = gerar_dre_mensal(2027, 11)
        itens_nov = {
            item["codigo"]: item["valor"]
            for item in dre_nov["despesas_operacionais_itens"]
        }
        self.assertEqual(itens_nov[COD_DECIMO_TERCEIRO_FERIAS], Decimal("2500.00"))

        # 4. Lançamento individual (Benefício VT/VA) e cancelamento estornando Financeiro e DRE
        resp_ind = self.client.post(
            reverse("rh:lancamentos"),
            {
                "acao": "individual",
                "funcionario": str(func_op.pk),
                "tipo": LancamentoRH.TipoLancamento.BENEFICIOS,
                "competencia_ano": "2027",
                "competencia_mes": "5",
                "valor_bruto": "350.00",
                "acrescimos": "50.00",
                "descontos": "20.00",
                "data_vencimento": "2027-05-05",
                "forma_pagamento": ContaPagar.FormaPagamento.PIX,
                "observacao": "VT + VA Maio",
            },
        )
        self.assertEqual(resp_ind.status_code, 302)
        lanc_ben = LancamentoRH.objects.get(tipo=LancamentoRH.TipoLancamento.BENEFICIOS)
        self.assertEqual(lanc_ben.valor_liquido, Decimal("380.00"))
        self.assertEqual(gerar_dre_mensal(2027, 5)["despesas_operacionais"], Decimal("380.00"))

        # Cancelar lançamento estorna da DRE e cancela a Conta a Pagar
        resp_cancel = self.client.post(
            reverse("rh:cancelar_lancamento", args=[lanc_ben.pk])
        )
        self.assertEqual(resp_cancel.status_code, 302)
        lanc_ben.refresh_from_db()
        lanc_ben.conta_pagar.refresh_from_db()
        self.assertEqual(lanc_ben.status, LancamentoRH.StatusLancamento.CANCELADO)
        self.assertEqual(lanc_ben.conta_pagar.status, ContaPagar.StatusConta.CANCELADA)
        self.assertEqual(gerar_dre_mensal(2027, 5)["despesas_operacionais"], Decimal("0.00"))

    def test_folha_ponto_calculo_horas_trabalhadas_e_lancamento_no_financeiro_dre(self):
        func = Funcionario.objects.create(
            nome="Rafael Costa",
            cpf="999.888.777-66",
            cargo="Auxiliar de Estoque",
            setor=Funcionario.SetorEmpresa.OPERACIONAL,
            salario_base=Decimal("2200.00"),
            horario_entrada=time(8, 0),
            horario_saida=time(17, 0),
            carga_horaria_semanal=44,
        )

        # 1. Calcula folha de ponto para Abril/2027: 220h divisor (R$ 10,00/h)
        # 200h normais (2000) + 10h extra 50% (150) + 4h extra 100% (80) - 2h falta (20) = R$ 2.210,00
        resp = self.client.post(
            reverse("rh:ponto_lista"),
            {
                "funcionario": str(func.pk),
                "competencia_ano": "2027",
                "competencia_mes": "4",
                "horas_previstas": "220.00",
                "horas_trabalhadas": "200.00",
                "horas_extras_50": "10.00",
                "horas_extras_100": "4.00",
                "horas_falta": "2.00",
                "observacao": "Apuração abril",
            },
        )
        self.assertEqual(resp.status_code, 302)

        fp = FolhaPonto.objects.get(funcionario=func, competencia_ano=2027, competencia_mes=4)
        self.assertEqual(fp.valor_hora, Decimal("10.0000"))
        self.assertEqual(fp.valor_salario_horas, Decimal("2000.00"))
        self.assertEqual(fp.valor_extras, Decimal("230.00"))
        self.assertEqual(fp.valor_descontos_falta, Decimal("20.00"))
        self.assertEqual(fp.valor_total_apurado, Decimal("2210.00"))
        self.assertEqual(fp.fgts_apurado, Decimal("176.80"))

        # 2. Lança a folha de ponto no Financeiro e DRE (com FGTS 8%)
        resp_lancar = self.client.post(
            reverse("rh:ponto_detalhe", args=[fp.pk]),
            {
                "acao": "lancar_financeiro",
                "data_vencimento": "2027-05-05",
                "incluir_fgts": "on",
                "data_vencimento_fgts": "2027-05-20",
                "forma_pagamento": ContaPagar.FormaPagamento.PIX,
            },
        )
        self.assertEqual(resp_lancar.status_code, 302)

        fp.refresh_from_db()
        self.assertEqual(fp.status, FolhaPonto.StatusFolha.LANCADA)
        self.assertIsNotNone(fp.lancamento_folha)
        self.assertIsNotNone(fp.lancamento_fgts)
        self.assertEqual(fp.lancamento_folha.valor_liquido, Decimal("2210.00"))
        self.assertEqual(fp.lancamento_fgts.valor_liquido, Decimal("176.80"))

        dre_abr = gerar_dre_mensal(2027, 4)
        itens_abr = {
            item["codigo"]: item["valor"]
            for item in dre_abr["despesas_operacionais_itens"]
        }
        self.assertEqual(itens_abr[COD_SALARIOS_OPERACIONAL], Decimal("2210.00"))
        self.assertEqual(itens_abr[COD_ENCARGOS_FGTS_INSS], Decimal("176.80"))

    def test_espelho_ponto_diario_recalcula_horas_normais_extras_e_faltas(self):
        func = Funcionario.objects.create(
            nome="Camila Rocha",
            cpf="222.333.444-55",
            cargo="Assistente Adm",
            setor=Funcionario.SetorEmpresa.ADMINISTRATIVO,
            salario_base=Decimal("2200.00"),
            horario_entrada=time(8, 0),
            horario_saida=time(17, 0),
            carga_horaria_semanal=44,
        )
        fp = FolhaPonto.objects.create(
            funcionario=func,
            competencia_ano=2027,
            competencia_mes=6,
            horas_previstas=Decimal("220.00"),
        )

        # Dia 01: 08:00 às 19:00 com 60min intervalo = 10h -> 8h normais + 2h extras 50%
        self.client.post(
            reverse("rh:ponto_detalhe", args=[fp.pk]),
            {
                "acao": "adicionar_registro",
                "data": "2027-06-01",
                "entrada": "08:00",
                "saida": "19:00",
                "intervalo_minutos": "60",
            },
        )
        # Dia 06 (domingo): 08:00 às 12:00 sem intervalo = 4h extras 100%
        self.client.post(
            reverse("rh:ponto_detalhe", args=[fp.pk]),
            {
                "acao": "adicionar_registro",
                "data": "2027-06-06",
                "entrada": "08:00",
                "saida": "12:00",
                "intervalo_minutos": "0",
                "feriado_ou_domingo": "on",
            },
        )
        # Dia 07: Falta (8h)
        self.client.post(
            reverse("rh:ponto_detalhe", args=[fp.pk]),
            {
                "acao": "adicionar_registro",
                "data": "2027-06-07",
                "falta": "on",
            },
        )

        fp.refresh_from_db()
        self.assertEqual(fp.horas_trabalhadas, Decimal("8.00"))
        self.assertEqual(fp.horas_extras_50, Decimal("2.00"))
        self.assertEqual(fp.horas_extras_100, Decimal("4.00"))
        self.assertEqual(fp.horas_falta, Decimal("8.00"))
        # 8h*10 (80) + 2h*15 (30) + 4h*20 (80) - 8h*10 (80) = R$ 110,00
        self.assertEqual(fp.valor_total_apurado, Decimal("110.00"))

    def test_relogio_ponto_ciclo_completo_sincroniza_folha_ponto_e_bloqueia_duplicidade(self):
        func = Funcionario.objects.create(
            nome="Diego Ferreira",
            cpf="333.444.555-66",
            cargo="Conferente",
            setor=Funcionario.SetorEmpresa.LOGISTICA,
            salario_base=Decimal("2200.00"),
            horario_entrada=time(8, 0),
            horario_saida=time(17, 0),
            carga_horaria_semanal=44,
            pin_ponto="4321",
        )

        dia = date(2027, 7, 1)  # Quinta-feira
        dt = lambda h, m: timezone.make_aware(datetime.combine(dia, time(h, m)))

        # Sequência automática: Entrada (08:00) -> Saída Int (12:00) -> Retorno Int (13:00) -> Saída (19:00)
        b1 = registrar_batida_ponto(identificador="4321", agora=dt(8, 0))
        self.assertEqual(b1.tipo, BatidaPonto.TipoBatida.ENTRADA)
        self.assertEqual(len(b1.codigo_autenticacao), 12)

        # Proteção anti-duplicidade (< 60s)
        with self.assertRaises(ValidationError):
            registrar_batida_ponto(identificador="4321", agora=dt(8, 0))

        # Batida imutável (não permite exclusão)
        with self.assertRaises(ValidationError):
            b1.delete()

        # Usa CPF sem máscara na 2ª batida
        b2 = registrar_batida_ponto(identificador="33344455566", agora=dt(12, 0))
        self.assertEqual(b2.tipo, BatidaPonto.TipoBatida.SAIDA_INTERVALO)

        b3 = registrar_batida_ponto(identificador="4321", agora=dt(13, 0))
        self.assertEqual(b3.tipo, BatidaPonto.TipoBatida.RETORNO_INTERVALO)

        b4 = registrar_batida_ponto(identificador="4321", agora=dt(19, 0))
        self.assertEqual(b4.tipo, BatidaPonto.TipoBatida.SAIDA)

        # Verifica sincronização automática com RegistroPonto e FolhaPonto:
        # 08:00 às 19:00 com 60min de intervalo = 10h -> 8h normais (R$ 80) + 2h extras 50% (R$ 30) = R$ 110,00
        fp = FolhaPonto.objects.get(funcionario=func, competencia_ano=2027, competencia_mes=7)
        reg = fp.registros.get(data=dia)
        self.assertEqual(reg.intervalo_minutos, 60)
        self.assertEqual(reg.horas_dia, Decimal("10.00"))
        self.assertEqual(fp.horas_trabalhadas, Decimal("8.00"))
        self.assertEqual(fp.horas_extras_50, Decimal("2.00"))
        self.assertEqual(fp.valor_total_apurado, Decimal("110.00"))

        # Testa registro via tela web /rh/relogio/
        resp_web = self.client.post(
            reverse("rh:relogio"),
            {"identificador": "4321", "tipo": "", "observacao": "Via terminal"},
        )
        self.assertEqual(resp_web.status_code, 200)
        self.assertContains(resp_web, "Comprovante de Registro de Ponto")
        self.assertContains(resp_web, "Diego Ferreira")

    def test_biometria_usb_webauthn_cadastro_autenticacao_e_anti_replay(self):
        func = Funcionario.objects.create(
            nome="Fernanda Lima",
            cpf="444.555.666-77",
            cargo="Supervisora",
            setor=Funcionario.SetorEmpresa.ADMINISTRATIVO,
            salario_base=Decimal("3500.00"),
            horario_entrada=time(8, 0),
            horario_saida=time(17, 0),
            carga_horaria_semanal=44,
        )

        # Tela /rh/biometria/ carrega normalmente
        resp_page = self.client.get(reverse("rh:biometria"))
        self.assertEqual(resp_page.status_code, 200)
        self.assertContains(resp_page, "Biometria USB")

        # 1. Inicia cadastro WebAuthn
        resp_ini = self.client.post(
            reverse("rh:webauthn_cadastro_iniciar"),
            data=json.dumps({"funcionario_id": func.pk}),
            content_type="application/json",
        )
        self.assertEqual(resp_ini.status_code, 200)
        challenge_reg = resp_ini.json()["publicKey"]["challenge"]

        def _b64url(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

        client_data_reg = _b64url(
            json.dumps(
                {
                    "type": "webauthn.create",
                    "challenge": challenge_reg,
                    "origin": "http://localhost:8000",
                }
            ).encode("utf-8")
        )
        cred_id = _b64url(b"credencial-leitor-digital-usb-001")

        # 2. Finaliza cadastro WebAuthn
        resp_fin = self.client.post(
            reverse("rh:webauthn_cadastro_finalizar"),
            data=json.dumps(
                {
                    "credential_id": cred_id,
                    "client_data_json": client_data_reg,
                    "attestation_object": _b64url(b"attestation-demo"),
                    "nome_dispositivo": "Leitor Digital USB Recepção",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_fin.status_code, 200)
        cred = CredencialBiometrica.objects.get(credential_id=cred_id)
        self.assertEqual(cred.funcionario, func)
        self.assertEqual(cred.tipo, CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN)

        # 3. Inicia autenticação WebAuthn no relógio
        resp_auth_ini = self.client.post(
            reverse("rh:webauthn_autenticar_iniciar"),
            data=json.dumps({}),
            content_type="application/json",
        )
        self.assertEqual(resp_auth_ini.status_code, 200)
        challenge_auth = resp_auth_ini.json()["publicKey"]["challenge"]

        client_data_auth = _b64url(
            json.dumps(
                {
                    "type": "webauthn.get",
                    "challenge": challenge_auth,
                    "origin": "http://localhost:8000",
                }
            ).encode("utf-8")
        )
        # rpIdHash (32 bytes) + flags (UP|UV = 0x05) + signCount (5)
        auth_data_5 = _b64url(b"\x01" * 32 + bytes([0x05]) + struct.pack(">I", 5))

        resp_auth_fin = self.client.post(
            reverse("rh:webauthn_autenticar_finalizar"),
            data=json.dumps(
                {
                    "credential_id": cred_id,
                    "client_data_json": client_data_auth,
                    "authenticator_data": auth_data_5,
                    "tipo": BatidaPonto.TipoBatida.ENTRADA,
                    "observacao": "Leitor USB entrada",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_auth_fin.status_code, 200)
        payload = resp_auth_fin.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["comprovante"]["funcionario"], "Fernanda Lima")
        self.assertEqual(
            payload["comprovante"]["metodo"], BatidaPonto.MetodoValidacao.DIGITAL_USB
        )

        cred.refresh_from_db()
        self.assertEqual(cred.contador_assinaturas, 5)
        self.assertIsNotNone(cred.ultimo_uso_em)

        # 4. Proteção anti-replay: signCount <= 5 deve ser recusado
        resp_auth_ini2 = self.client.post(
            reverse("rh:webauthn_autenticar_iniciar"),
            data=json.dumps({}),
            content_type="application/json",
        )
        ch2 = resp_auth_ini2.json()["publicKey"]["challenge"]
        client_data_replay = _b64url(
            json.dumps(
                {
                    "type": "webauthn.get",
                    "challenge": ch2,
                    "origin": "http://localhost:8000",
                }
            ).encode("utf-8")
        )
        auth_data_replay = _b64url(b"\x01" * 32 + bytes([0x05]) + struct.pack(">I", 4))
        resp_replay = self.client.post(
            reverse("rh:webauthn_autenticar_finalizar"),
            data=json.dumps(
                {
                    "credential_id": cred_id,
                    "client_data_json": client_data_replay,
                    "authenticator_data": auth_data_replay,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_replay.status_code, 400)
        self.assertIn("replay", resp_replay.json()["erro"].lower())

    def test_biometria_facial_camera_usb_reconhecimento_e_rejeicao(self):
        func = Funcionario.objects.create(
            nome="Marcos Vinicius",
            cpf="777.888.999-00",
            cargo="Vendedor",
            setor=Funcionario.SetorEmpresa.COMERCIAL,
            salario_base=Decimal("2400.00"),
            horario_entrada=time(9, 0),
            horario_saida=time(18, 0),
            carga_horaria_semanal=44,
        )

        # Vetor simulado 16x16 (256 pixels de luminância com padrão facial determinístico)
        vetor_base = [((i * 17) % 180) + 30 for i in range(256)]
        # Mesma face sob iluminação mais clara (+25 em cada pixel, pequeno ruído)
        vetor_mesma_face = [v + 25 + (1 if i % 5 == 0 else 0) for i, v in enumerate(vetor_base)]
        # Face totalmente diferente (padrão invertido)
        vetor_outra_pessoa = [255 - v for v in vetor_base]

        resp_cad = self.client.post(
            reverse("rh:facial_cadastrar"),
            data=json.dumps(
                {
                    "funcionario_id": func.pk,
                    "vetor_facial": vetor_base,
                    "foto_referencia": "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
                    "nome_dispositivo": "Webcam Logitech USB",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_cad.status_code, 200)
        self.assertTrue(resp_cad.json()["ok"])

        # Reconhecimento positivo (mesma pessoa com iluminação diferente)
        resp_ok = self.client.post(
            reverse("rh:facial_autenticar"),
            data=json.dumps(
                {
                    "vetor_facial": vetor_mesma_face,
                    "foto_registro": "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
                    "tipo": BatidaPonto.TipoBatida.ENTRADA,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_ok.status_code, 200)
        data_ok = resp_ok.json()
        self.assertTrue(data_ok["ok"])
        self.assertEqual(data_ok["comprovante"]["funcionario"], "Marcos Vinicius")
        self.assertEqual(
            data_ok["comprovante"]["metodo"], BatidaPonto.MetodoValidacao.FACIAL_USB
        )
        self.assertGreaterEqual(Decimal(data_ok["confianca"]), Decimal("95.0"))

        batida = BatidaPonto.objects.get(pk=data_ok["comprovante"]["id"])
        self.assertTrue(batida.foto_registro.startswith("data:image/jpeg;base64,"))

        # Rejeição para rosto diferente
        resp_neg = self.client.post(
            reverse("rh:facial_autenticar"),
            data=json.dumps({"vetor_facial": vetor_outra_pessoa}),
            content_type="application/json",
        )
        self.assertEqual(resp_neg.status_code, 400)
        self.assertIn("não reconhecido", resp_neg.json()["erro"].lower())

    def test_api_ponto_leitor_usb_externo_requer_token_e_registra_batida(self):
        func = Funcionario.objects.create(
            nome="Patrícia Alves",
            cpf="666.777.888-99",
            cargo="Financeiro",
            setor=Funcionario.SetorEmpresa.FINANCEIRO,
            salario_base=Decimal("3200.00"),
            pin_ponto="9090",
        )
        url_api = reverse("rh:api_ponto_biometria")

        with patch.dict(os.environ, {"BIOMETRIA_API_TOKEN": "segredo-usb-123"}):
            # Sem token -> 403
            resp_403 = self.client.post(
                url_api,
                data=json.dumps({"identificador": "9090"}),
                content_type="application/json",
            )
            self.assertEqual(resp_403.status_code, 403)

            # Com token correto -> 200 e registra batida API_USB
            resp_200 = self.client.post(
                url_api,
                data=json.dumps(
                    {
                        "identificador": "666.777.888-99",
                        "dispositivo": "Control iD iDBio USB",
                        "confianca": "99.5",
                        "tipo": BatidaPonto.TipoBatida.ENTRADA,
                    }
                ),
                content_type="application/json",
                HTTP_X_BIOMETRIA_TOKEN="segredo-usb-123",
            )
            self.assertEqual(resp_200.status_code, 200)
            body = resp_200.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["comprovante"]["funcionario"], "Patrícia Alves")
            self.assertEqual(
                body["comprovante"]["metodo"], BatidaPonto.MetodoValidacao.API_USB
            )
            batida = BatidaPonto.objects.get(pk=body["comprovante"]["id"])
            self.assertEqual(batida.confianca_biometria, Decimal("99.50"))

    def test_app_pwa_meu_ponto_geofencing_comprovante_folha_e_isolamento(self):
        # 1. RH cadastra a sede da empresa (Av. Paulista, SP) com raio de 150m
        resp_local = self.client.post(
            reverse("rh:locais"),
            {
                "acao": "criar",
                "nome": "Matriz Centro",
                "endereco": "Av. Paulista, 1000",
                "latitude": "-23.561414",
                "longitude": "-46.655881",
                "raio_metros": "150",
            },
        )
        self.assertEqual(resp_local.status_code, 302)
        local = LocalTrabalho.objects.get(nome="Matriz Centro")

        # Cadastra Juliana no sistema principal criando sua senha de acesso ao App
        resp_cad_ju = self.client.post(
            reverse("rh:funcionarios"),
            {
                "nome": "Juliana Santos",
                "cpf": "123.456.789-01",
                "cargo": "Atendente",
                "setor": Funcionario.SetorEmpresa.COMERCIAL,
                "salario_base": "2200.00",
                "horario_entrada": "08:00",
                "horario_saida": "17:00",
                "carga_horaria_semanal": "44",
                "pin_ponto": "2580",
                "senha_app": "ju@2027",
                "confirmar_senha_app": "ju@2027",
            },
        )
        self.assertEqual(resp_cad_ju.status_code, 302)
        func1 = Funcionario.objects.get(cpf="123.456.789-01")

        # Bruno criado sem senha do app inicialmente
        func2 = Funcionario.objects.create(
            nome="Bruno Oliveira",
            cpf="987.654.321-09",
            cargo="Estoquista",
            setor=Funcionario.SetorEmpresa.LOGISTICA,
            salario_base=Decimal("2000.00"),
            pin_ponto="1357",
        )

        # 2. Cliente mobile anônimo (sem login administrativo no ERP)
        mobile = Client()

        # Atalho /ponto/ e arquivos PWA respondem corretamente
        self.assertEqual(mobile.get("/ponto/").status_code, 302)
        resp_manifest = mobile.get(reverse("rh:app_ponto_manifest"))
        self.assertEqual(resp_manifest.status_code, 200)
        self.assertEqual(resp_manifest.json()["short_name"], "Meu Ponto")
        self.assertEqual(mobile.get(reverse("rh:app_ponto_sw")).status_code, 200)
        self.assertEqual(mobile.get(reverse("rh:app_ponto_icon")).status_code, 200)

        # Sem login no app -> redireciona para /entrar/
        self.assertRedirects(
            mobile.get(reverse("rh:app_ponto_home")),
            reverse("rh:app_ponto_login"),
        )

        # CPF não cadastrado no sistema principal não entra
        resp_nao_cad = mobile.post(
            reverse("rh:app_ponto_login"),
            {"cpf": "000.000.000-00", "senha": "qualquer"},
        )
        self.assertEqual(resp_nao_cad.status_code, 200)
        self.assertContains(resp_nao_cad, "CPF ou senha inválidos")

        # Funcionário sem senha_app cadastrada não entra (nem com o PIN)
        resp_sem_senha = mobile.post(
            reverse("rh:app_ponto_login"),
            {"cpf": func2.cpf, "senha": "1357"},
        )
        self.assertEqual(resp_sem_senha.status_code, 200)
        self.assertContains(resp_sem_senha, "ainda não foi criada")

        # PIN no lugar da senha do app NÃO entra
        resp_pin_bloqueado = mobile.post(
            reverse("rh:app_ponto_login"),
            {"cpf": "12345678901", "senha": "2580"},
        )
        self.assertEqual(resp_pin_bloqueado.status_code, 200)
        self.assertContains(resp_pin_bloqueado, "CPF ou senha inválidos")

        # Login válido no App Meu Ponto com CPF + Senha cadastrada
        resp_ok_login = mobile.post(
            reverse("rh:app_ponto_login"),
            {"cpf": "12345678901", "senha": "ju@2027"},
        )
        self.assertRedirects(resp_ok_login, reverse("rh:app_ponto_home"))

        # Isolamento: funcionário logado no app NÃO acessa área administrativa do ERP
        resp_erp = mobile.get(reverse("rh:funcionarios"))
        self.assertEqual(resp_erp.status_code, 302)
        self.assertIn("/contas/login/", resp_erp["Location"])

        # 3. Tentativa de bater ponto FORA da área da empresa (~1,1 km distante) -> bloqueada
        resp_fora = mobile.post(
            reverse("rh:app_ponto_bater"),
            data=json.dumps(
                {
                    "latitude": "-23.571414",
                    "longitude": "-46.655881",
                    "precisao_gps": "12.0",
                }
            ),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_fora.status_code, 400)
        self.assertIn("fora da área da empresa", resp_fora.json()["erro"].lower())

        # 4. Batida DENTRO da área da empresa (~22 m de distância) -> aprovada!
        resp_dentro = mobile.post(
            reverse("rh:app_ponto_bater"),
            data=json.dumps(
                {
                    "latitude": "-23.561600",
                    "longitude": "-46.655881",
                    "precisao_gps": "8.5",
                    "tipo": BatidaPonto.TipoBatida.ENTRADA,
                }
            ),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_dentro.status_code, 200)
        payload = resp_dentro.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["comprovante"]["local"], "Matriz Centro")

        batida = BatidaPonto.objects.get(pk=payload["comprovante"]["id"])
        self.assertEqual(batida.metodo_validacao, BatidaPonto.MetodoValidacao.APP_GPS)
        self.assertEqual(batida.local_trabalho, local)
        self.assertLessEqual(batida.distancia_empresa_metros, Decimal("30.00"))

        # 5. Funcionário vê seus comprovantes, recibo imprimível e sua folha de ponto
        resp_lista = mobile.get(reverse("rh:app_ponto_comprovantes"))
        self.assertEqual(resp_lista.status_code, 200)
        self.assertContains(resp_lista, batida.nsr_formatado)

        resp_recibo = mobile.get(
            reverse("rh:app_ponto_comprovante_detalhe", args=[batida.pk])
        )
        self.assertEqual(resp_recibo.status_code, 200)
        self.assertContains(resp_recibo, batida.codigo_autenticacao)
        self.assertContains(resp_recibo, "Matriz Centro")

        resp_folha = mobile.get(reverse("rh:app_ponto_folha"))
        self.assertEqual(resp_folha.status_code, 200)
        self.assertContains(resp_folha, "Juliana Santos")

        # 6. RH define senha do App para Bruno pela tela de edição e Bruno faz login
        resp_edit = self.client.post(
            reverse("rh:editar_funcionario", args=[func2.pk]),
            {
                "nome": func2.nome,
                "cpf": func2.cpf,
                "cargo": func2.cargo,
                "setor": func2.setor,
                "salario_base": "2000.00",
                "carga_horaria_semanal": "44",
                "ativo": "on",
                "nova_senha_app": "bruno#2027",
                "confirmar_nova_senha_app": "bruno#2027",
            },
        )
        self.assertEqual(resp_edit.status_code, 302)

        # Outro funcionário logado no app NÃO consegue abrir comprovante da Juliana (404)
        mobile2 = Client()
        resp_login2 = mobile2.post(
            reverse("rh:app_ponto_login"),
            {"cpf": func2.cpf, "senha": "bruno#2027"},
        )
        self.assertRedirects(resp_login2, reverse("rh:app_ponto_home"))
        resp_alheio = mobile2.get(
            reverse("rh:app_ponto_comprovante_detalhe", args=[batida.pk])
        )
        self.assertEqual(resp_alheio.status_code, 404)

        # 7. Se exigir_selfie=True, bloqueia batida sem foto e aceita com foto
        local.exigir_selfie = True
        local.save(update_fields=["exigir_selfie"])
        resp_sem_foto = mobile2.post(
            reverse("rh:app_ponto_bater"),
            data=json.dumps({"latitude": "-23.561414", "longitude": "-46.655881"}),
            content_type="application/json",
        )
        self.assertEqual(resp_sem_foto.status_code, 400)
        self.assertIn("selfie", resp_sem_foto.json()["erro"].lower())

        resp_com_foto = mobile2.post(
            reverse("rh:app_ponto_bater"),
            data=json.dumps(
                {
                    "latitude": "-23.561414",
                    "longitude": "-46.655881",
                    "foto_registro": "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_com_foto.status_code, 200)
