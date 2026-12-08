"""Deterministic bilingual intent hints; not a semantic guarantee."""
from __future__ import annotations
import re
import unicodedata

TERMS = {
    "giriş": ("login", "auth"), "kullanıcı": ("user", "account"),
    "güvenlik": ("security", "auth"), "doğrula": ("validation", "verify"),
    "sertifika": ("certificate", "cert"), "şifreleme": ("encryption", "cipher"),
    "şifre": ("password",), "tarama": ("scan", "scanner"),
    "risk": ("risk", "severity"), "skor": ("score",),
    "grafik": ("chart", "graph"), "renk": ("color", "theme"),
    "buton": ("button",), "düğme": ("button",),
    "tasarım": ("design", "layout", "style"), "arayüz": ("ui", "component"),
    "ekran": ("screen", "page"), "veritaban": ("database", "db"),
    "olay": ("incident", "event"), "hata": ("error", "bug"),
    "bildirim": ("notification", "alert"), "geçmiş": ("history",),
    "dağıtım": ("deploy", "deployment"), "performans": ("performance", "latency"),
    "filtre": ("filter",), "rapor": ("report",), "kayıt": ("record", "log"),
}
STOP = {"bir", "the", "and", "for", "with", "from", "this", "that",
        "add", "fix", "change", "update", "improve", "ekle", "düzelt",
        "değiştir", "yap", "daha", "olarak", "için", "hale", "getir",
        "olsun", "biraz", "çok", "yeni", "mevcut", "ve", "ile"}

def fold(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                   if not unicodedata.combining(c)).replace("ı", "i")

def technical_terms(task: str) -> list[str]:
    words = re.findall(r"[^\W_]+", task, re.UNICODE)
    out = []
    for raw in words:
        word = raw.lower()
        if len(word) < 3 or fold(word) in {fold(s) for s in STOP}:
            continue
        aliases = [alias for key, values in TERMS.items()
                   if fold(word).startswith(fold(key)) for alias in values]
        for term in (*aliases, word):
            if term not in out:
                out.append(term)
    return out

def classify_intent(task: str) -> dict:
    words = set(technical_terms(task))
    if words & {"database", "migration", "auth", "security", "encryption",
                "terraform", "kubernetes", "deployment", "certificate"}:
        mode, profile = "deep", "default"
    elif words & {"color", "theme", "button", "style", "css"} and not words & {
            "api", "backend", "database", "feature", "auth"}:
        mode, profile = "fast", "frontend"
    else:
        mode = "standard"
        profile = ("frontend" if words & {"ui", "component", "dashboard", "chart", "layout"}
                   else "backend-api" if words & {"api", "endpoint", "backend"} else "default")
    return {"mode": mode, "profile": profile, "terms": technical_terms(task)}
