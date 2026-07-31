#!/usr/bin/env python3
"""
Weather Agent (A2A Listener / Server)

Agente A2A que ofrece una skill/tool de meteorología:
consulta Internet (Open-Meteo) y devuelve el tiempo actual de una ciudad.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette

from a2a.helpers import (
    get_message_text,
    new_task_from_user_message,
    new_text_message,
    new_text_part,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    TaskState,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("weather-agent")

HOST = "127.0.0.1"
PORT = 9999
BASE_URL = f"http://{HOST}:{PORT}"

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WEATHER_CODES = {
    0: "cielo despejado",
    1: "mayormente despejado",
    2: "parcialmente nublado",
    3: "nublado",
    45: "niebla",
    48: "niebla con escarcha",
    51: "llovizna ligera",
    53: "llovizna moderada",
    55: "llovizna intensa",
    61: "lluvia ligera",
    63: "lluvia moderada",
    65: "lluvia intensa",
    71: "nieve ligera",
    73: "nieve moderada",
    75: "nieve intensa",
    80: "chubascos ligeros",
    81: "chubascos moderados",
    82: "chubascos violentos",
    95: "tormenta",
}


def extract_city(text: str) -> str:
    """Extrae el nombre de ciudad del mensaje del usuario."""
    patterns = [
        r"(?:tiempo|clima|weather|temperatura)\s+(?:en|de|para|in)\s+([A-Za-zÁÉÍÓÚÜÑáéíóúüñ .'-]+)",
        r"(?:en|de|para|in)\s+([A-Za-zÁÉÍÓÚÜÑáéíóúüñ .'-]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            city = match.group(1).strip(" .,!?:;")
            if city:
                return city
    cleaned = text.strip(" .,!?:;")
    return cleaned or "Madrid"


async def fetch_weather(city: str) -> dict[str, Any]:
    """Consulta geocoding + forecast en Open-Meteo (sin API key)."""
    async with httpx.AsyncClient(timeout=20.0) as client:
        geo = await client.get(
            GEOCODING_URL,
            params={"name": city, "count": 1, "language": "es", "format": "json"},
        )
        geo.raise_for_status()
        results = geo.json().get("results") or []
        if not results:
            raise ValueError(f"No se encontró la ciudad '{city}'")

        place = results[0]
        lat = place["latitude"]
        lon = place["longitude"]
        label = ", ".join(
            part
            for part in [
                place.get("name"),
                place.get("admin1"),
                place.get("country"),
            ]
            if part
        )

        forecast = await client.get(
            FORECAST_URL,
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "timezone": "auto",
            },
        )
        forecast.raise_for_status()
        current = forecast.json().get("current") or {}
        code = int(current.get("weather_code", -1))

        return {
            "city": label,
            "temperature_c": current.get("temperature_2m"),
            "humidity_pct": current.get("relative_humidity_2m"),
            "wind_kmh": current.get("wind_speed_10m"),
            "condition": WEATHER_CODES.get(code, f"código meteorológico {code}"),
            "observed_at": current.get("time"),
        }


def format_weather(data: dict[str, Any]) -> str:
    return (
        f"Tiempo en {data['city']}: {data['condition']}. "
        f"Temperatura {data['temperature_c']}°C, "
        f"humedad {data['humidity_pct']}%, "
        f"viento {data['wind_kmh']} km/h "
        f"(observado: {data['observed_at']})."
    )


class WeatherAgent:
    async def invoke(self, user_request: str) -> str:
        city = extract_city(user_request)
        logger.info("Consultando tiempo para ciudad=%s", city)
        data = await fetch_weather(city)
        return format_weather(data)


class WeatherAgentExecutor(AgentExecutor):
    def __init__(self) -> None:
        self.agent = WeatherAgent()

    async def execute(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        if context.current_task:
            task = context.current_task
        else:
            task = new_task_from_user_message(context.message)
            await event_queue.enqueue_event(task)

        updater = TaskUpdater(
            event_queue=event_queue, task_id=task.id, context_id=task.context_id
        )
        await updater.update_status(
            state=TaskState.TASK_STATE_WORKING,
            message=new_text_message("Consultando el tiempo en Internet..."),
        )

        query = get_message_text(context.message)
        try:
            if not query:
                result = "Indica una ciudad, por ejemplo: 'tiempo en Madrid'."
            else:
                result = await self.agent.invoke(query)
            await updater.add_artifact(
                parts=[new_text_part(text=result, media_type="text/plain")],
                name="weather_result",
            )
            await updater.update_status(
                state=TaskState.TASK_STATE_COMPLETED,
                message=new_text_message("Consulta meteorológica completada."),
            )
            logger.info("Respuesta: %s", result)
        except Exception as exc:
            logger.exception("Error en WeatherAgent")
            await updater.update_status(
                state=TaskState.TASK_STATE_FAILED,
                message=new_text_message(f"Error al obtener el tiempo: {exc}"),
            )

    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise NotImplementedError("Cancel no está soportado en este PoC.")


def build_agent_card() -> AgentCard:
    skill = AgentSkill(
        id="get_weather",
        name="Get Weather",
        description=(
            "Obtiene el tiempo actual de una ciudad consultando Internet "
            "(API Open-Meteo)."
        ),
        tags=["weather", "internet", "tool", "open-meteo"],
        examples=[
            "¿Qué tiempo hace en Madrid?",
            "weather in Tokyo",
            "temperatura en Buenos Aires",
        ],
        input_modes=["text/plain"],
        output_modes=["text/plain"],
    )
    return AgentCard(
        name="Weather-Tool-Agent",
        description=(
            "Agente A2A que ofrece un servicio/tool de meteorología "
            "conectándose a Internet."
        ),
        version="1.0.0",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(streaming=True),
        supported_interfaces=[
            AgentInterface(
                protocol_binding="JSONRPC",
                url=BASE_URL,
                protocol_version="1.0",
            )
        ],
        skills=[skill],
    )


def build_app() -> Starlette:
    agent_card = build_agent_card()
    request_handler = DefaultRequestHandler(
        agent_executor=WeatherAgentExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=agent_card,
    )
    routes = []
    routes.extend(create_agent_card_routes(agent_card))
    routes.extend(create_jsonrpc_routes(request_handler, "/"))
    return Starlette(routes=routes)


def main() -> None:
    logger.info("Iniciando Weather-Tool-Agent en %s", BASE_URL)
    logger.info("Agent Card: %s/.well-known/agent-card.json", BASE_URL)
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
