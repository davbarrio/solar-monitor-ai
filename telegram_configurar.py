"""Permite verificar bot, identificar el chat y enviar un mensaje de prueba."""
from __future__ import annotations
import argparse
import requests
from solar_core import load_config, load_env
from notificaciones import send_text, credenciales


def main():
    p = argparse.ArgumentParser(description="Preparación bot Telegram")
    p.add_argument("--chat-id", action="store_true", help="Consultar IDs de chats después de /start")
    p.add_argument("--test", action="store_true", help="Enviar mensaje de prueba")
    a = p.parse_args()
    if a.chat_id:
        token, _ = credenciales()
        if token is None:
            token = load_env().get("TELEGRAM_BOT_TOKEN", "")
        if not token or token.startswith("PON_"):
            print("Primero escribe TELEGRAM_BOT_TOKEN en .env; no lo compartas.")
            return
        try:
            r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15)
            r.raise_for_status()
            updates = r.json().get("result", [])
            chats = {}
            for event in updates:
                obj = event.get("message") or event.get("my_chat_member") or {}
                c = obj.get("chat", {})
                if c.get("id") is not None:
                    chats[c["id"]] = c.get("title") or c.get("first_name") or "Chat"
            if not chats:
                print("Sin mensajes. Abre tu bot en Telegram, pulsa Iniciar o envía /start y repite.")
            for cid, title in chats.items():
                print("Chat:", title, "| CHAT_ID:", cid)
        except Exception as exc:
            print("Error consultando getUpdates:", type(exc).__name__)
    elif a.test:
        cfg = load_config()
        cfg["telegram_enabled"] = True
        if send_text(cfg, "✅ Prueba Monitor Solar IA: Telegram configurado correctamente."):
            print("Mensaje de prueba enviado.")
        else:
            print("No se pudo enviar; revisa .env, /start y conexión a Internet.")
    else:
        p.print_help()


if __name__ == "__main__":
    main()
