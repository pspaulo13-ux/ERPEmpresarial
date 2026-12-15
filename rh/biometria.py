import base64
import json
import math
import secrets
import struct
import subprocess
import sys
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import BatidaPonto, CredencialBiometrica, Funcionario
from .services import registrar_batida_ponto


def _b64url_decode(data: str) -> bytes:
    texto = (data or "").strip()
    padding = "=" * (-len(texto) % 4)
    try:
        return base64.urlsafe_b64decode(texto + padding)
    except Exception as exc:
        raise ValidationError("Payload biométrico base64url inválido.") from exc


def gerar_challenge_webauthn() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def validar_client_data_json(
    client_data_b64: str,
    *,
    tipo_esperado: str,
    challenge_esperado: str,
) -> dict:
    raw = _b64url_decode(client_data_b64)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValidationError("Dados WebAuthn (clientDataJSON) inválidos.") from exc

    if payload.get("type") != tipo_esperado:
        raise ValidationError("Tipo de operação WebAuthn inválido.")

    challenge_recebido = (payload.get("challenge") or "").rstrip("=")
    if not challenge_esperado or challenge_recebido != challenge_esperado.rstrip("="):
        raise ValidationError("Desafio de segurança WebAuthn expirado ou inválido.")

    return payload


def extrair_flags_e_contador_auth_data(auth_data_b64: str) -> tuple[int, int]:
    """Extrai flags (UP/UV) e signCount (anti-replay) do authenticatorData WebAuthn."""
    raw = _b64url_decode(auth_data_b64)
    if len(raw) < 37:
        raise ValidationError("authenticatorData WebAuthn incompleto.")
    flags = raw[32]
    sign_count = struct.unpack(">I", raw[33:37])[0]
    user_present = bool(flags & 0x01)
    if not user_present:
        raise ValidationError("Presença do usuário não confirmada pelo leitor biométrico.")
    return flags, sign_count


def cadastrar_credencial_webauthn(
    funcionario: Funcionario,
    *,
    credential_id: str,
    client_data_b64: str,
    attestation_b64: str,
    challenge_esperado: str,
    nome_dispositivo: str = "",
) -> CredencialBiometrica:
    """Registra uma credencial biométrica USB (Leitor Digital / Windows Hello / FIDO2)."""
    if not funcionario.ativo:
        raise ValidationError("Funcionário inativo não pode cadastrar biometria.")

    cred_id = (credential_id or "").strip()
    if not cred_id:
        raise ValidationError("ID da credencial biométrica ausente.")

    validar_client_data_json(
        client_data_b64,
        tipo_esperado="webauthn.create",
        challenge_esperado=challenge_esperado,
    )

    if CredencialBiometrica.objects.filter(credential_id=cred_id).exists():
        raise ValidationError(
            "Esta credencial biométrica já está cadastrada para um funcionário."
        )

    return CredencialBiometrica.objects.create(
        funcionario=funcionario,
        tipo=CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN,
        nome_dispositivo=(nome_dispositivo or "Leitor Digital / Windows Hello USB").strip()[:150],
        credential_id=cred_id,
        chave_publica=attestation_b64 or "",
        contador_assinaturas=0,
        ativo=True,
    )


def autenticar_batida_webauthn(
    *,
    credential_id: str,
    client_data_b64: str,
    auth_data_b64: str,
    challenge_esperado: str,
    tipo_batida: str = "",
    ip_origem: str | None = None,
    observacao: str = "",
    agora=None,
) -> BatidaPonto:
    """Valida a autenticação do leitor biométrico USB e registra a batida de ponto."""
    validar_client_data_json(
        client_data_b64,
        tipo_esperado="webauthn.get",
        challenge_esperado=challenge_esperado,
    )
    _, sign_count = extrair_flags_e_contador_auth_data(auth_data_b64)

    with transaction.atomic():
        cred = (
            CredencialBiometrica.objects.select_for_update(of=("self",))
            .select_related("funcionario")
            .filter(
                credential_id=(credential_id or "").strip(),
                tipo=CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN,
                ativo=True,
            )
            .first()
        )
        if cred is None:
            raise ValidationError(
                "Biometria não reconhecida ou desativada. Cadastre a digital no menu Biometria USB."
            )

        if sign_count > 0 and cred.contador_assinaturas > 0 and sign_count <= cred.contador_assinaturas:
            raise ValidationError(
                "Contador de segurança do leitor biométrico inválido (possível replay)."
            )

        batida = registrar_batida_ponto(
            funcionario=cred.funcionario,
            tipo=tipo_batida,
            metodo_validacao=BatidaPonto.MetodoValidacao.DIGITAL_USB,
            confianca_biometria=Decimal("100.00"),
            ip_origem=ip_origem,
            observacao=(observacao or f"Validado via {cred.nome_dispositivo}")[:150],
            agora=agora,
        )

        cred.contador_assinaturas = max(cred.contador_assinaturas, sign_count)
        cred.ultimo_uso_em = timezone.now()
        cred.save(update_fields=["contador_assinaturas", "ultimo_uso_em"])
        return batida


def normalizar_vetor_facial(vetor: list) -> list[float]:
    """Normaliza o vetor facial (média zero + norma L2 unitária) para invariância de iluminação."""
    if not isinstance(vetor, list) or len(vetor) < 16:
        raise ValidationError(
            "Assinatura facial inválida. Posicione o rosto na câmera USB e tente novamente."
        )
    try:
        valores = [float(x) for x in vetor]
    except (TypeError, ValueError) as exc:
        raise ValidationError("Vetor facial contém valores inválidos.") from exc

    media = sum(valores) / len(valores)
    centrados = [v - media for v in valores]
    norma = math.sqrt(sum(v * v for v in centrados))
    if norma < 1e-6:
        raise ValidationError(
            "Imagem da câmera muito escura ou sem contraste. Melhore a iluminação e tente novamente."
        )
    return [round(v / norma, 6) for v in centrados]


def similaridade_facial(v1: list[float], v2: list[float]) -> Decimal:
    """Retorna a similaridade cosseno normalizada em percentual (0.00 a 100.00)."""
    if len(v1) != len(v2) or not v1:
        return Decimal("0.00")
    dot = sum(a * b for a, b in zip(v1, v2))
    dot = max(-1.0, min(1.0, dot))
    # Mapeia [-1, 1] -> [0, 100] enfatizando correlações positivas
    pct = max(0.0, dot) * 100.0
    return Decimal(f"{pct:.2f}")


def cadastrar_facial_usb(
    funcionario: Funcionario,
    *,
    vetor_facial: list,
    foto_referencia: str = "",
    nome_dispositivo: str = "",
) -> CredencialBiometrica:
    """Cadastra (ou atualiza) a assinatura facial capturada via câmera USB."""
    if not funcionario.ativo:
        raise ValidationError("Funcionário inativo não pode cadastrar biometria facial.")

    vetor_norm = normalizar_vetor_facial(vetor_facial)
    dispositivo = (nome_dispositivo or "Câmera Facial USB").strip()[:150]

    with transaction.atomic():
        cred = CredencialBiometrica.objects.filter(
            funcionario=funcionario,
            tipo=CredencialBiometrica.TipoBiometria.FACIAL_CAMERA_USB,
            ativo=True,
        ).first()

        if cred is not None:
            cred.vetor_facial = vetor_norm
            cred.foto_referencia = foto_referencia or ""
            cred.nome_dispositivo = dispositivo
            cred.save(
                update_fields=["vetor_facial", "foto_referencia", "nome_dispositivo"]
            )
            return cred

        return CredencialBiometrica.objects.create(
            funcionario=funcionario,
            tipo=CredencialBiometrica.TipoBiometria.FACIAL_CAMERA_USB,
            nome_dispositivo=dispositivo,
            vetor_facial=vetor_norm,
            foto_referencia=foto_referencia or "",
            ativo=True,
        )


def autenticar_batida_facial(
    *,
    vetor_facial: list,
    foto_registro: str = "",
    funcionario_id: int | None = None,
    limiar_pct: Decimal = Decimal("82.00"),
    tipo_batida: str = "",
    ip_origem: str | None = None,
    observacao: str = "",
    agora=None,
) -> tuple[BatidaPonto, Decimal]:
    """
    Identifica o funcionário comparando o vetor capturado pela câmera USB
    com as credenciais faciais cadastradas e registra a batida de ponto.
    """
    vetor_norm = normalizar_vetor_facial(vetor_facial)

    qs = CredencialBiometrica.objects.select_related("funcionario").filter(
        tipo=CredencialBiometrica.TipoBiometria.FACIAL_CAMERA_USB,
        ativo=True,
        funcionario__ativo=True,
    )
    if funcionario_id:
        qs = qs.filter(funcionario_id=funcionario_id)

    candidatos = list(qs)
    if not candidatos:
        raise ValidationError(
            "Nenhuma biometria facial cadastrada. Cadastre o rosto do funcionário em Biometria USB."
        )

    melhor_cred = None
    melhor_score = Decimal("0.00")
    for cred in candidatos:
        if not cred.vetor_facial:
            continue
        score = similaridade_facial(vetor_norm, cred.vetor_facial)
        if score > melhor_score:
            melhor_score = score
            melhor_cred = cred

    if melhor_cred is None or melhor_score < limiar_pct:
        raise ValidationError(
            f"Rosto não reconhecido com confiança suficiente "
            f"(melhor correspondência: {melhor_score:.1f}%, mínimo: {limiar_pct:.0f}%). "
            f"Aproxime o rosto da câmera USB com boa iluminação ou use PIN/Digital."
        )

    batida = registrar_batida_ponto(
        funcionario=melhor_cred.funcionario,
        tipo=tipo_batida,
        metodo_validacao=BatidaPonto.MetodoValidacao.FACIAL_USB,
        confianca_biometria=melhor_score,
        foto_registro=foto_registro or "",
        ip_origem=ip_origem,
        observacao=(observacao or f"Reconhecimento facial ({melhor_cred.nome_dispositivo})")[:150],
        agora=agora,
    )
    melhor_cred.ultimo_uso_em = timezone.now()
    melhor_cred.save(update_fields=["ultimo_uso_em"])
    return batida, melhor_score


def detectar_dispositivos_usb_locais() -> list[dict]:
    """
    Lista leitores biométricos e câmeras USB conectados ao PC Windows (somente leitura).
    Retorna lista vazia silenciosamente em ambientes sem acesso ao PowerShell/PnP.
    """
    if sys.platform != "win32":
        return []

    comando = (
        "Get-PnpDevice -Class Biometric,Camera,Image -Status OK -ErrorAction SilentlyContinue "
        "| Select-Object FriendlyName,Class,Manufacturer,InstanceId "
        "| ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", comando],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        saida = (proc.stdout or "").strip()
        if not saida:
            return []
        dados = json.loads(saida)
        if isinstance(dados, dict):
            dados = [dados]
        dispositivos = []
        for item in dados:
            dispositivos.append(
                {
                    "nome": item.get("FriendlyName") or "Dispositivo USB",
                    "classe": item.get("Class") or "",
                    "fabricante": item.get("Manufacturer") or "",
                    "id_usb": item.get("InstanceId") or "",
                }
            )
        return dispositivos
    except Exception:
        return []
