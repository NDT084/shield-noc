"""Configuration lue dans l'environnement (et le fichier .env en local)."""
import ipaddress
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


MODES_LLM = ("anthropic", "groq", "simulation")


@dataclass(frozen=True)
class Settings:
    # LLM
    llm_mode: str = field(default_factory=lambda: os.environ.get("SHIELD_LLM", "auto"))
    model: str = field(default_factory=lambda: os.environ.get("SHIELD_MODEL", "claude-opus-5-5"))
    groq_model: str = field(default_factory=lambda: os.environ.get(
        "SHIELD_GROQ_MODEL", "openai/gpt-oss-120b"))
    # Modèle Groq utilisé si le premier échoue ou atteint sa limite (vide = pas de repli)
    groq_model_secours: str = field(default_factory=lambda: os.environ.get(
        "SHIELD_GROQ_MODEL_SECOURS", "qwen/qwen3.8-27b"))
    effort: str = field(default_factory=lambda: os.environ.get("SHIELD_EFFORT", "low"))
    max_tokens: int = field(default_factory=lambda: _int("SHIELD_MAX_TOKENS", 8000))
    # Garde-fous de la boucle
    time_budget_s: int = field(default_factory=lambda: _int("SHIELD_TIME_BUDGET_S", 60))
    max_tool_calls: int = field(default_factory=lambda: _int("SHIELD_MAX_TOOL_CALLS", 15))
    max_output_chars: int = field(default_factory=lambda: _int("SHIELD_MAX_OUTPUT_CHARS", 2000))
    # Labo
    lab_subnet: str = field(default_factory=lambda: os.environ.get("SHIELD_LAB_SUBNET", "172.20.0.0/24"))
    dns_server: str = field(default_factory=lambda: os.environ.get("SHIELD_DNS_SERVER", "172.20.0.53"))
    log_dir: str = field(default_factory=lambda: os.environ.get("SHIELD_LOG_DIR", "/var/log/shield"))
    db_path: str = field(default_factory=lambda: os.environ.get("SHIELD_DB_PATH", "data/shield.db"))
    injector_url: str = field(default_factory=lambda: os.environ.get("SHIELD_INJECTOR_URL", "http://172.20.0.200:8081"))
    fix_token: str = field(default_factory=lambda: os.environ.get("FIX_TOKEN", ""))

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.ip_network(self.lab_subnet)

    @property
    def mode_effectif(self) -> str:
        """groq, anthropic ou simulation.

        auto : Groq si GROQ_API_KEY est présente, sinon Claude si ANTHROPIC_API_KEY
        est présente, sinon simulation. Pour forcer Claude alors que les deux clés
        sont là : SHIELD_LLM=anthropic.
        """
        mode = self.llm_mode.strip().lower()
        if mode in MODES_LLM:
            return mode
        if os.environ.get("GROQ_API_KEY", "").strip():
            return "groq"
        if os.environ.get("ANTHROPIC_API_KEY", "").strip():
            return "anthropic"
        return "simulation"

    @property
    def modele_effectif(self) -> str:
        """Nom du modèle réellement utilisé, pour les incidents et /sante."""
        return {"anthropic": self.model, "groq": self.groq_model}.get(self.mode_effectif,
                                                                      "simulation")

# Noms connus du labo, résolus localement (pas de dépendance au DNS pour cibler un hôte)
LAB_HOSTS: dict[str, str] = {
    "target-web": "172.20.0.10",
    "web.lab.local": "172.20.0.10",
    "target-dns": "172.20.0.53",
    "dns.lab.local": "172.20.0.53",
    "passerelle": "172.20.0.1",
    "gw.lab.local": "172.20.0.1",
}

# Sources de logs lisibles par l'agent (lecture seule)
LOG_SOURCES: dict[str, str] = {
    "nginx_access": "nginx_access.log",
    "nginx_error": "nginx_error.log",
    "dnsmasq": "dnsmasq.log",
}


def get_settings() -> Settings:
    return Settings()
