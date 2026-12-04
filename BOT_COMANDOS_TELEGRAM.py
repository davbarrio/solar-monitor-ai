"""Bot de Telegram para consultas BAJO DEMANDA del Monitor Solar IA.

NO ejecuta lecturas Modbus ni órdenes al inversor; solo consulta SQLite.
Ejecutar como proceso independiente de monitor.py y dashboard.py.
Requiere que el bot no tenga otro consumidor de getUpdates o webhook activo.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path

import requests

from solar_core import BASE, load_env, load_config, db_connect, latest_sample


LOG = logging.getLogger("bot_solar")
ALLOWED_COMMANDS = {"/start", "/ayuda", "/estado", "/informe", "/grafica"}
REPORT_COOLDOWN_SECONDS = 15 * 60  # proteger CPU del GEEKOM: 1 Qwen cada 15 min como máximo


def parse_chat_ids(raw: str) -> set[int]:
    """Extrae IDs numéricos de chats; admite grupo negativo y lista con comas."""
    ids: set[int] = set()
    for value in (raw or "").split(","):
        value = value.strip()
        if value and value.lstrip("-").isdigit():
            ids.add(int(value))
    return ids


def parse_allowed_users(raw: str) -> set[int]:
    return {user_id for user_id in parse_chat_ids(raw) if user_id > 0}


def extract_command(text: str, my_username: str) -> str | None:
    """Permite /informe y /informe@MiBot en grupos sin aceptar otros bots."""
    raw = (text or "").strip().split(maxsplit=1)
    if not raw:
        return None
    first = raw[0].lower()
    if not first.startswith("/"):
        return None
    command, sep, target = first.partition("@")
    if sep and target != my_username.lower().lstrip("@"):
        return None
    return command if command in ALLOWED_COMMANDS else None


class ApiTelegram:
    def __init__(self, token: str):
        if not token or token.startswith("PON_"):
            raise ValueError("Configura TELEGRAM_BOT_TOKEN en .env")
        self.token = token
        self.session = requests.Session()

    def api(self, method: str, data: dict | None = None, *, files=None, timeout: int = 20) -> dict:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            response = self.session.post(url, data=data, files=files, timeout=timeout)
            result = response.json()
        except Exception as exc:
            # Las excepciones de requests pueden contener la URL (incluido token).
            raise RuntimeError("Fallo de conexión con la API de Telegram") from None
        if not isinstance(result, dict) or not result.get("ok"):
            detail = str(result.get("description", "respuesta no válida")) if isinstance(result, dict) else "respuesta no válida"
            detail = detail.replace(self.token, "[TOKEN OCULTO]")
            raise RuntimeError(f"Telegram {method}: {detail}")
        return result

    def send(self, chat_id: int, msg: str) -> None:
        # Telegram limita sendMessage a 4096 caracteres. Cortes por líneas/parrafos.
        text = msg.strip() or "(mensaje vacío)"
        while text:
            if len(text) <= 3900:
                part, text = text, ""
            else:
                cut = text.rfind("\n", 0, 3900)
                if cut < 1200:
                    cut = 3900
                part, text = text[:cut], text[cut:].lstrip("\n")
            self.api("sendMessage", {"chat_id": chat_id, "text": part}, timeout=20)

    def photo(self, chat_id: int, filepath: Path, caption: str = "") -> None:
        with filepath.open("rb") as f:
            self.api("sendPhoto", {"chat_id": chat_id, "caption": caption[:900]},
                     files={"photo": (filepath.name, f, "image/png")}, timeout=50)


class BotSolar:
    def __init__(self, api: ApiTelegram, chats: set[int], users: set[int], username: str):
        self.api = api
        self.chats = chats
        self.users = users
        self.username = username
        self.last_report_mono: float = -REPORT_COOLDOWN_SECONDS

    def authorize(self, chat_id: int, user_id: int) -> bool:
        return chat_id in self.chats and (not self.users or user_id in self.users)

    def status(self, chat_id: int) -> None:
        db = db_connect()
        try:
            last = latest_sample(db)
        finally:
            db.close()
        if not last:
            self.api.send(chat_id, "Todavía no existen lecturas en datos/solar.db.")
            return
        instant = datetime.fromtimestamp(last["ts"])
        age = max(0, (datetime.now() - instant).total_seconds() / 60)
        def fmt(key: str, suffix: str) -> str:
            val = last.get(key)
            return f"{val:.1f} {suffix}" if val is not None else "sin lectura"
        stale = f"\n⚠️ DATOS ANTIGUOS: hace {age:.0f} min" if age > 15 else ""
        self.api.send(chat_id, (
            f"☀️ ESTADO SOLAR (última lectura)\n"
            f"Hora: {instant:%d/%m/%Y %H:%M:%S}{stale}\n"
            f"Producción FV: {fmt('pv_total_w','W')}\n"
            f"Consumo vivienda: {fmt('load_w','W')}\n"
            f"Potencia red (signo Modbus): {fmt('grid_signed_w','W')}\n"
            f"Batería: {fmt('battery_soc','%')}\n"
            f"Tensión: {fmt('grid_v','V')} · Frecuencia: {fmt('grid_hz','Hz')}\n"
            "Datos guardados; no se consulta directamente al inversor."
        ))

    def graph(self, chat_id: int) -> None:
        from notificaciones import make_chart
        db = db_connect()
        try:
            last = latest_sample(db)
            if not last:
                self.api.send(chat_id, "No hay datos para generar la gráfica.")
                return
            day = datetime.fromtimestamp(last["ts"]).strftime("%Y-%m-%d")
            chart = make_chart(db, day)
        finally:
            db.close()
        if chart:
            self.api.photo(chat_id, chart, f"Gráfica solar · {day} (solo lecturas disponibles)")
        else:
            self.api.send(chat_id, "La gráfica necesita al menos dos lecturas del día.")

    def report(self, chat_id: int) -> None:
        now = time.monotonic()
        remaining = REPORT_COOLDOWN_SECONDS - (now - self.last_report_mono)
        if remaining > 0:
            self.api.send(chat_id, f"Qwen está limitado para proteger la CPU del GEEKOM. Inténtalo en {int(remaining / 60) + 1} min.")
            return
        # Reservar el turno de Qwen ANTES de iniciar una generación lenta.
        self.last_report_mono = now
        self.api.send(chat_id, "☀️ Generando informe con el histórico y Qwen local. Te lo enviaré a este mismo chat.")
        from INFORME_MANUAL_IA import prepare_report
        from notificaciones import make_chart
        db = db_connect()
        try:
            day, header, explanation = prepare_report(db, load_config())
            chart = make_chart(db, day)
        finally:
            db.close()
        self.api.send(chat_id, header)
        if explanation:
            self.api.send(chat_id, "🤖 ANÁLISIS DE QWEN\n" + explanation)
        else:
            self.api.send(chat_id, "Qwen no respondió; el informe numérico y la valoración basada en reglas siguen disponibles.")
        if chart:
            self.api.photo(chat_id, chart, f"Evolución solar y consumo · {day}")

    def handle(self, update: dict) -> None:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id, user_id = chat.get("id"), sender.get("id")
        if not isinstance(chat_id, int) or not isinstance(user_id, int):
            return
        command = extract_command(message.get("text", ""), self.username)
        if not command:
            return
        if not self.authorize(chat_id, user_id):
            LOG.warning("Comando rechazado desde chat %s, usuario %s", chat_id, user_id)
            return  # no revelar información a chats/usuarios no autorizados
        try:
            if command in ("/start", "/ayuda"):
                self.api.send(chat_id, "☀️ MONITOR SOLAR IA\n/estado — última lectura\n/informe — análisis de Qwen + gráfica (máximo cada 15 min)\n/grafica — gráfica del día\n/ayuda — este menú\nLas alertas automáticas siguen funcionando por separado.")
            elif command == "/estado":
                self.status(chat_id)
            elif command == "/grafica":
                self.graph(chat_id)
            elif command == "/informe":
                self.report(chat_id)
        except Exception as exc:
            LOG.exception("Error atendiendo el comando %s", command)
            try:
                self.api.send(chat_id, "No pude completar la petición. Revisa la ventana del bot en el GEEKOM y verifica Ollama/SQLite.")
            except Exception:
                LOG.warning("No se pudo informar del error al chat %s", chat_id)


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    env = load_env()
    chats = parse_chat_ids(env.get("TELEGRAM_CHAT_ID", ""))
    users = parse_allowed_users(env.get("TELEGRAM_ALLOWED_USER_IDS", ""))
    if not chats:
        raise SystemExit("Configura al menos un TELEGRAM_CHAT_ID numérico en .env")
    client = ApiTelegram(env.get("TELEGRAM_BOT_TOKEN", ""))
    bot_info = client.api("getMe", timeout=15)["result"]
    username = bot_info.get("username", "")
    if not username:
        raise SystemExit("No se pudo identificar el nombre del bot en Telegram")
    webhook = client.api("getWebhookInfo", timeout=15)["result"].get("url", "")
    if webhook:
        raise SystemExit("El bot tiene un webhook activo; getUpdates no puede utilizarse a la vez. No se ha modificado el webhook.")
    LOG.info("Bot @%s activo, chats autorizados: %s; usuarios restringidos: %s", username, sorted(chats), bool(users))
    # Ignorar mensajes pendientes antiguos: evita informes repetidos tras un reinicio.
    old = client.api("getUpdates", {"offset": -1, "limit": 1, "timeout": 0}, timeout=15)["result"]
    offset = max((x["update_id"] for x in old), default=-1) + 1 if old else None
    handler = BotSolar(client, chats, users, username)
    LOG.info("Escuchando comandos; ahora envía /ayuda en Telegram. Ctrl+C para detener.")
    while True:
        try:
            params = {"timeout": 25, "limit": 25, "allowed_updates": '["message"]'}
            if offset is not None:
                params["offset"] = offset
            updates = client.api("getUpdates", params, timeout=40)["result"]
            for update in updates:
                offset = update["update_id"] + 1
                handler.handle(update)
        except KeyboardInterrupt:
            LOG.info("Bot detenido por el usuario")
            break
        except RuntimeError as exc:
            # Un 409 revela otro consumidor; no reintentar indefinidamente.
            if "409" in str(exc) or "Conflict" in str(exc) or "conflict" in str(exc):
                LOG.error("Otro programa usa getUpdates con este bot (409). Cierra la segunda instancia.")
                break
            LOG.warning("Problema al consultar Telegram; reintento en 10 s: %s", exc)
            time.sleep(10)
        except Exception:
            LOG.exception("Error inesperado en recepción")
            time.sleep(10)


if __name__ == "__main__":
    run()
