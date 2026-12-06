"""
JARVIS Local - Redaccion de secretos
Detecta y redacta API keys, tokens, passwords y cookies en texto.
"""

import re

SECRET_PATTERNS = [
    (r'sk-[A-Za-z0-9_-]{20,}', "[OPENAI_API_KEY]"),
    (r'sk-ant-[A-Za-z0-9_-]{20,}', "[ANTHROPIC_API_KEY]"),
    (r'AIza[0-9A-Za-z_-]{20,}', "[GOOGLE_API_KEY]"),
    (r'ghp_[A-Za-z0-9]{20,}', "[GITHUB_TOKEN]"),
    (r'gho_[A-Za-z0-9]{20,}', "[GITHUB_OAUTH_TOKEN]"),
    (r'ghu_[A-Za-z0-9]{20,}', "[GITHUB_USER_TOKEN]"),
    (r'ghs_[A-Za-z0-9]{20,}', "[GITHUB_SERVER_TOKEN]"),
    (r'ghr_[A-Za-z0-9]{20,}', "[GITHUB_REFRESH_TOKEN]"),
    (r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}', "[JWT_TOKEN]"),
    # OJO: el grupo 1 aqui es la ETIQUETA (password/token/...), no el
    # valor secreto -- el reemplazo `\1=[REDACTED]` solo debe reinsertar
    # la etiqueta. Antes el grupo capturaba el propio secreto y se
    # reinsertaba intacto en el "texto redactado".
    # `psk` y `802-11-wireless-security.psk`: la clave de un WiFi tal como la
    # escupe `nmcli ... --show-secrets` (FASE F · F2). JARVIS no maneja
    # contraseñas de WiFi, pero si una se colara en un log o en el prompt, se
    # redacta aquí igual que password/token.
    (r'\b((?:[\w.-]+\.)?psk|password|passwd|pwd|secret|token|key|api_key)\s*[:=]\s*'
     r'["\']?[^\s"\'&|<>{}\\$]{8,}["\']?',
     r'\1=[REDACTED]'),
    # Secretos dichos/escritos en español con contexto: "mi contraseña es X",
    # "clave: X", "pin 482913", "código de verificación X". El valor debe tener
    # algún dígito (evita redactar "la clave es importante").
    (r'\b((?:contrase(?:ñ|n)a|clave|pin|c(?:ó|o)digo|token)(?:\s+(?:de|del)\s+\w+)?'
     r'\s*(?:es|son|:|=)?\s*)["\']?(?=[^\s"\']*\d)[^\s"\'&|<>{}\\$,;]{4,}["\']?',
     r'\1[REDACTED]'),
    (r'(?:Authorization|Bearer)\s+[A-Za-z0-9_\-\.=]{20,}', "[AUTH_HEADER]"),
    (r'-----BEGIN (RSA|EC|DSA|OPENSSH) PRIVATE KEY-----[\s\S]*?-----END \1 PRIVATE KEY-----',
     "[PRIVATE_KEY]"),
    (r'xox[bpras]-[A-Za-z0-9-]{10,}', "[SLACK_TOKEN]"),
    (r'\bAC[a-f0-9]{32}\b', "[TWILIO_ACCOUNT_SID]"),
    (r'\bses-[a-z]+-[a-z0-9]*\d[a-z0-9]*\b', "[AWS_SES_TOKEN]"),
    # Contrasena de aplicacion de Gmail: 16 caracteres alfanumericos,
    # tipicamente mostrados en 4 grupos de 4 separados por espacios.
    # Exige contexto (gmail / app password / contraseña de aplicación) cerca:
    # sin él, cualquier frase de cuatro palabras de 4 letras la dispara.
    (r'((?:gmail|app\s*password|contrase(?:ñ|n)a\s+de\s+aplicaci(?:ó|o)n)[^\n]{0,40}?'
     r'[:=\s]\s*)[a-zA-Z]{4}\s[a-zA-Z]{4}\s[a-zA-Z]{4}\s[a-zA-Z]{4}\b',
     r'\1[GMAIL_APP_PASSWORD]'),
    # WolframAlpha App ID: p.ej. "XXXXXX-XXXXXXXXXX".
    (r'\b[A-Z0-9]{6}-[A-Z0-9]{10}\b', "[WOLFRAM_APP_ID]"),
    # Tokens OAuth2 de Google (access / refresh token).
    (r'\bya29\.[A-Za-z0-9_-]{20,}', "[GOOGLE_OAUTH_ACCESS_TOKEN]"),
    (r'\b1//[A-Za-z0-9_-]{20,}', "[GOOGLE_OAUTH_REFRESH_TOKEN]"),
]


def redact_secrets(text: str) -> tuple[str, int]:
    """
    Redacta secretos en el texto.

    Returns:
        Tuple[str, int]: (texto_redactado, numero_de_secretos_encontrados)
    """
    redacted = text
    count = 0
    for pattern, replacement in SECRET_PATTERNS:
        found = len(re.findall(pattern, redacted, re.IGNORECASE))
        if found > 0:
            redacted = re.sub(pattern, replacement, redacted, flags=re.IGNORECASE)
            count += found
    return redacted, count


def contains_secrets(text: str) -> bool:
    """Verifica si el texto contiene algun patron de secreto."""
    _, count = redact_secrets(text)
    return count > 0
