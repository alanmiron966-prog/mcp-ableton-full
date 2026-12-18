"""MCP server: puente entre Claude y el Remote Script AbletonClaude (socket local 127.0.0.1:9877)."""
import asyncio
import hashlib
import shutil
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Literal

import alsauto
import analysis
import livepaths
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

HOST = "127.0.0.1"
PORT = int(os.environ.get("ABLETON_CLAUDE_PORT", "9877"))
HOME = os.environ.get("ABLETON_CLAUDE_HOME", os.path.join(os.path.expanduser("~"), ".ableton-mcp"))
PROFILE = os.path.join(HOME, "perfil.json")
PRESETS = os.environ.get("ABLETON_CLAUDE_PRESETS", os.path.join(livepaths.user_library() or HOME, "Claude Presets"))
MAC = sys.platform == "darwin"
AUDIO_EXT = (".wav", ".mp3", ".flac", ".aif", ".aiff", ".m4a", ".ogg")

# "Mezcla en una orden": la misma receta sirve al prompt /mezclar y a "mezcla mi track" escrito a mano.
MEZCLA = (
    "Mezcla el track abierto entero, sin parar a preguntar entre pasos, en este orden:\n"
    "1) ableton_status, ableton_get_profile y ableton_list_tracks. Si set_abierto es null, pide Ctrl+S (Cmd+S en Mac) con nombre y espera. "
    "Clasifica cada pista por su nombre y dispositivos: kick, bajo, bateria (clap, hats, perc), synths/lead, pads, voz, fx.\n"
    "2) Niveles: pon los faders a 0 dB, reproduce desde el drop (ableton_locators o el tramo mas lleno) y mide 4 s con "
    "ableton_meters. Baja (no subas) cada pista con ableton_set_mixer hasta que el kick sea lo mas alto (~0.80), el bajo "
    "justo debajo y el resto por debajo del bajo; el master nunca por encima de 0.90. Vuelve a medir para comprobarlo.\n"
    "3) EQ (de plugins_listos, si no EQ Eight): filtro paso alto en todo menos kick y bajo (30-40 Hz en bajo; 150-250 Hz en "
    "hats, synths, pads y voz), recorte suave de 2-3 dB en 250-400 Hz en pads y synths, y en el bajo deja hueco al kick.\n"
    "4) Bombeo con el kick: si el compresor permite elegir la fuente de sidechain, ponlo en bajo y pads y avisa de que "
    "la fuente (Kick) se elige con un clic; si no, Auto Pan en modo tremolo sincronizado a 1/4 en bajo y pads.\n"
    "5) Espacio: un retorno con reverb y otro con delay si no existen; envios a pads, synths, voz y clap (nunca a kick ni "
    "bajo). Paneo: kick, bajo y voz al centro; hats y percusion +-0.2 a 0.4; capas de synth repartidas.\n"
    "6) Comprueba: ableton_record_master, ableton_reload_set(confirm=True) y ableton_compare_reference (o ableton_analyze_audio si no "
    "hay referencias). Corrige lo que salga en 'notas' y repite una vez.\n"
    "7) Guarda con ableton_save_project y resume en 5 lineas: que cambiaste en cada pista y que no pudiste comprobar."
)

mcp = MCPServer(
    "ableton_mcp",
    instructions=(
        "Si piden mezclar el track (\"mezcla mi track\", \"mezclalo\"), sigue esta receta:\n" + MEZCLA + "\n"
        "Controla Ableton Live abierto. Pistas: indice 0.., 'r0' para retornos, 'master', o su nombre (mejor el nombre: los indices se recorren al mover pistas). "
        "Antes de tocar un plugin, mira sus parametros con ableton_device_params. "
        "Para valores reales usa display (ej. '250 Hz', '-3 dB'); el servidor convierte. "
        "Al empezar llama a ableton_status: si trae 'aviso', diselo al usuario antes de seguir. "
        "Al producir, marca las secciones (intro, break, drop, outro) con ableton_locators. "
        "Luego llama a ableton_get_profile. Si plugins_pendientes es true (instalacion nueva o plugins sin "
        "probar), lo primero, antes del onboarding: avisa que vas a analizar sus plugins (unos minutos, con un set "
        "vacio abierto) y llama a ableton_scan_plugins; si Live se cierra con un plugin, que lo abra y vuelve a "
        "llamarla. Despues, si configurado es false, haz el onboarding preguntando solo lo que "
        "este en 'falta', una pregunta cada vez y en este orden: nombre artistico; generos; bpm (recomienda tu un rango "
        "tipico del genero, ej. UK garage 130-138, tech house 124-128, techno 130-140, y que elija); 3 artistas de "
        "referencia (para entender su sonido); 1-3 temas de referencia (enlace de YouTube o ruta de un archivo de audio) "
        "y que le gusta de cada uno. Guardalos con ableton_set_profile y ableton_add_reference. Para mezclar usa solo plugins de 'plugins_listos'. "
        "get_profile tambien trae el resumen de samples y librerias (escaneadas al conectar): para elegir sonidos "
        "usa ableton_find_samples con tipo (kick, clap, hat_closed...) antes que palabras sueltas. "
        "El master se hace en el mismo proyecto de la produccion y la mezcla (cadena en el Main, medir con "
        "ableton_record_master), sin exportar la mezcla ni preguntarlo; solo masteriza aparte si el usuario lo pide. "
        "Si perfil.proyectos tiene alguno, al empezar pregunta antes de nada: seguir con el ultimo (di su nombre, "
        "cuando fue y lo pendiente) o empezar uno nuevo; si sigue y set_abierto es otro, pidele que abra ese set. "
        "Al acabar cada tarea y cuando el usuario se despida, apunta el avance con ableton_save_project. "
        "Al producir: cada sonido en su propia pista MIDI con su Simpler (kick, clap, hat cerrado, hat abierto, "
        "perc... por separado, nunca juntos en un Drum Rack) para procesarlos aparte. Kick y bajo tambien "
        "en pistas separadas, sin agrupar ni enrutar a un bus. Produce siempre en el Arrangement: dibuja los MIDI "
        "con ableton_arrange_clip, nunca clips de Session (create_clip/add_notes solo si el usuario lo pide). "
        "Cuando pidan una cancion, entrega el proyecto terminado sin parar entre fases: 1) produccion de la "
        "cancion entera (intro, breaks sin kick, drops, outro), 2) mezcla (EQ, sidechain, reverb/delay, paneo, "
        "niveles), 3) master en el Main medido contra la referencia con ableton_record_master y "
        "ableton_compare_reference. Como medir exige el set guardado, al empezar pide que lo guarde con nombre "
        "(Ctrl+S o Cmd+S en Mac) si set_abierto es null. Al final resume que se hizo y que no se pudo comprobar."
    ),
)

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
ADD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

Track = int | str


def _sin_confirmar(accion: str, **datos: Any) -> dict:
    return {"sin_confirmar": accion, **datos, "para_hacerlo": "repite la llamada con confirm=True"}


async def _track_name(track: Track) -> str:
    return next((t["name"] for t in await call_live("list_tracks") if str(t["ref"]) == str(track)), str(track))


Source = Literal["plugins", "audio_effects", "instruments", "midi_effects", "drums", "sounds", "user_library", "packs", "all"]


async def call_live(type_: str, **params: Any) -> Any:
    # shortcut: una conexion por comando; si se vuelve lento con muchas llamadas, mantener la conexion abierta.
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(HOST, PORT), 3)
    except (OSError, asyncio.TimeoutError):
        raise ToolError(
            "No conecto con Ableton. Abre Live y en Preferencias > Link, Tempo & MIDI elige "
            "'AbletonClaude' como Control Surface."
        )
    try:
        clean = {k: v for k, v in params.items() if v is not None}
        writer.write((json.dumps({"type": type_, "params": clean}) + "\n").encode())
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), 20)
    finally:
        writer.close()
    if not line:
        raise ToolError("Ableton cerro la conexion sin responder.")
    resp = json.loads(line)
    if not resp.get("ok"):
        err = resp.get("error", "Error desconocido en Ableton")
        if err.startswith("Comando desconocido"):
            err += ". Live tiene cargado un Remote Script viejo: reinicia Live."
        raise ToolError(err)
    return resp["result"]


REPO_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "remote_script", "AbletonClaude",
                           "__init__.py")


def _script_aviso(status: dict) -> str | None:
    """Aviso si el Remote Script que tiene Live no es el del repo (se copio uno nuevo y Live no se reinicio)."""
    try:
        with open(REPO_SCRIPT, "rb") as f:
            repo = hashlib.sha1(f.read().replace(b"\r\n", b"\n")).hexdigest()[:12]
    except OSError:
        return None  # instalado sin el repo: nada con que comparar
    if status.get("script") != repo:
        return "Live tiene cargada otra version del Remote Script: copia la nueva (python install.py) y reinicia Live."
    return None


@mcp.tool(annotations=READ)
async def ableton_status() -> dict:
    """Tempo, si esta sonando, compas, posicion del cabezal (bar) y numero de pistas del proyecto abierto.
    Trae 'aviso' si Live tiene cargado un Remote Script distinto del instalado."""
    st = await call_live("status")
    aviso = _script_aviso(st)
    return {**st, "aviso": aviso} if aviso else st


@mcp.tool(annotations=ADD)
async def ableton_locators(add: list[dict] | None = None, remove: list[float] | None = None,
                           confirm: bool = False) -> list | dict:
    """Marcadores del Arrangement. add=[{"name": "Drop 1", "bar": 49}, ...] crea o renombra (compas 1 = inicio);
    remove=[49, ...] borra los de esos compases. Sin nada solo los lista. Marca cada seccion al producir.
    Borrar pide confirm=True: sin el no hace nada y devuelve lo que haria; ensenaselo al usuario."""
    if not add and not remove:
        return await call_live("locators")
    if remove and not confirm:
        return _sin_confirmar("borrar marcadores", marcadores=[m for m in await call_live("locators")
                                                               if m["bar"] in [float(b) for b in remove]])
    back = (await call_live("status"))["bar"]
    for _ in range(2 * (len(add or []) + len(remove or [])) + 1):  # como mucho un ciclo de cabezal por marcador
        r = await call_live("locators", add=add, remove=remove)
        if not (isinstance(r, dict) and "pendiente" in r):
            break
    else:
        raise ToolError("Live no movio el cabezal al compas %s" % r["pendiente"])
    await call_live("locators", seek_bar=back)
    return r


@mcp.tool(annotations=READ)
async def ableton_list_tracks() -> list:
    """Todas las pistas (normales, retornos 'rN' y 'master') con volumen, pan, envios, mute/solo y dispositivos."""
    return await call_live("list_tracks")


@mcp.tool(annotations=READ)
async def ableton_meters(seconds: float = 1.0) -> dict:
    """Pico de salida de cada pista (0..1, ~0.92 = 0 dBFS) durante `seconds`. Live debe estar reproduciendo."""
    peaks: dict[str, float] = {}
    for _ in range(max(1, int(seconds * 10))):
        for k, v in (await call_live("meters")).items():
            peaks[k] = max(peaks.get(k, 0.0), v)
        await asyncio.sleep(0.1)
    return peaks


@mcp.tool(annotations=WRITE)
async def ableton_set_mixer(
    track: Track,
    volume_db: float | None = None,
    pan: float | None = None,
    send: int | None = None,
    send_db: float | None = None,
    mute: bool | None = None,
    solo: bool | None = None,
) -> dict:
    """Ajusta el mixer de una pista. volume_db en dB (ej. -6). pan de -1 (izq) a 1 (der).
    send = indice del envio (0 = A) junto con send_db."""
    return await call_live("set_mixer", track=track, volume_db=volume_db, pan=pan,
                         send=send, send_db=send_db, mute=mute, solo=solo)


@mcp.tool(annotations=READ)
async def ableton_list_browser(source: Source = "plugins", query: str = "", limit: int = 200) -> list:
    """Busca en el Browser de Live. source='plugins' lista VST/AU instalados (FabFilter, etc.)."""
    return await call_live("list_browser", source=source, query=query, limit=limit)


@mcp.tool(annotations=ADD)
async def ableton_load_device(track: Track, name: str, source: Source = "plugins") -> dict:
    """Carga un plugin o dispositivo en la pista (al final de su cadena). name admite parte del nombre: 'Pro-Q 4'."""
    if os.path.exists(os.path.join(PRESETS, _safe(name) + ".adg")):
        source = "user_library"  # el Rack de Claude Presets trae los parametros expuestos
    return await call_live("load_device", track=track, name=name, source=source)


@mcp.tool(annotations=ADD)
async def ableton_create_track(kind: Literal["audio", "midi", "return"] = "audio", name: str | None = None,
                               index: int | None = None) -> dict:
    """Crea una pista nueva al final, o en `index` (si cae dentro de un grupo, entra en ese grupo).
    kind='return' crea un retorno ('rN')."""
    return await call_live("create_track", kind=kind, name=name, index=index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                      openWorldHint=False))
async def ableton_track_props(track: Track, name: str | None = None, color: str | None = None) -> dict:
    """Renombra una pista o grupo y/o cambia su color (hex '#FF3300'). Live lo ajusta a su paleta."""
    return await call_live("track_props", track=track, name=name,
                           color=int(color.lstrip("#"), 16) if color else None)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False,
                                      openWorldHint=False))
async def ableton_delete_track(track: Track, confirm: bool = False) -> dict:
    """Borra una pista (se puede deshacer con Ctrl+Z en Live).
    Sin confirm=True no hace nada y devuelve lo que haria: ensenaselo al usuario y repite con confirm=True."""
    if not confirm:
        return _sin_confirmar("borrar pista", track=track, name=await _track_name(track))
    return await call_live("delete_track", track=track)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False,
                                      openWorldHint=False))
async def ableton_delete_device(track: Track, device: int, confirm: bool = False) -> dict:
    """Quita el dispositivo `device` (indice en la cadena) de la pista. Se deshace con Ctrl+Z en Live.
    Sin confirm=True no hace nada y devuelve lo que haria: ensenaselo al usuario y repite con confirm=True."""
    if not confirm:
        t = next((t for t in await call_live("list_tracks") if str(track) in (str(t["ref"]), t["name"])), {})
        devs = t.get("devices", [])
        return _sin_confirmar("quitar dispositivo", track=t.get("name", track),
                              device=devs[device] if 0 <= device < len(devs) else device)
    return await call_live("delete_device", track=track, device=device)


@mcp.tool(annotations=READ)
async def ableton_device_params(track: Track, device: int | str, match: str | None = None,
                                offset: int = 0, limit: int = 50) -> dict:
    """Parametros de un dispositivo (indice o parte del nombre) con su valor visible ('250 Hz'), por paginas:
    devuelve `total` y como mucho `limit` (max 100) desde `offset`; si hay mas, `siguiente` es el offset a pedir.
    Dentro de Racks: device '0/1/2' = dispositivo 0, su cadena 1, dispositivo 2; un Rack trae 'chains'.
    match filtra por parte del nombre (ej. 'Band 1'). Nombres reales de las bandas:
    Pro-Q 4 'Band N Used/Enabled/Frequency/Gain/Q/Shape/Slope/Dynamic Range/Dynamics Enabled/Threshold/Attack/
    Release' (N desde 1). ZL Equalizer: numero pegado al final desde 0: 'Filter Status0' (Off/Bypass/On: el On de
    la banda), 'Freq0', 'Gain0', 'Q0', 'Dynamic ON0', 'Threshold (dB)0', 'Knee Width0', 'Attack0', 'Release0'."""
    limit = max(1, min(limit, PARAMS_LOTE * 2))
    r = await call_live("device_params", track=track, device=device, match=match, offset=offset, limit=limit)
    if offset + len(r["params"]) < r["total"]:
        r["siguiente"] = offset + len(r["params"])
    return r


PARAMS_LOTE = 50  # cambios por llamada a Live: con cientos de golpe Live se colgaba (ZL, 611 parametros)


@mcp.tool(annotations=WRITE)
async def ableton_set_device_param(
    track: Track, device: int | str, param: int | str | None = None, value: float | None = None,
    display: str | None = None, changes: list[dict] | None = None
) -> dict:
    """Cambia un parametro. Usa display con unidades reales ('250 Hz', '-3 dB', '2.5 kHz', '100 ms'),
    el texto de una opcion de lista ('Low Cut', 'Opto') o value interno. param es el nombre exacto o el indice:
    si una parte del nombre coincide con varios, falla y dice cuales.
    Para muchos a la vez: changes=[{"param", "display" o "value"}, ...]; se envian en tandas de 50 y, si una
    falla, para ahi y dice cuantos se aplicaron."""
    if changes is None:
        return await call_live("set_device_param", track=track, device=device, param=param, value=value,
                               display=display)
    done: list = []
    for i in range(0, len(changes), PARAMS_LOTE):
        try:
            done += await call_live("set_device_params", track=track, device=device,
                                    changes=changes[i:i + PARAMS_LOTE])
        except ToolError as e:
            raise ToolError("Fallo la tanda que empieza en el cambio %d (%s). Tandas anteriores ya aplicadas: %d "
                            "cambios de %d; no se envio el resto." % (i, e, len(done), len(changes)))
        await asyncio.sleep(0.05)
    return {"aplicados": len(done), "cambios": done}


# ---------- produccion: cancion, clips y notas ----------
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


@mcp.tool(annotations=WRITE)
async def ableton_set_song(tempo: float | None = None, numerator: int | None = None, denominator: int | None = None,
                           key: str | None = None, scale: str | None = None) -> dict:
    """Tempo (BPM), compas y tonalidad del proyecto. key: 'C'..'B' con '#' (ej. 'F#').
    scale: nombre de escala de Live ('Major', 'Minor', 'Dorian'...)."""
    root = None
    if key is not None:
        k = key.strip().upper()
        if k not in NOTE_NAMES:  # shortcut: solo sostenidos; anadir bemoles si Claude los pide
            raise ToolError("key debe ser una de %s" % ", ".join(NOTE_NAMES))
        root = NOTE_NAMES.index(k)
    r = await call_live("set_song", tempo=tempo, numerator=numerator, denominator=denominator,
                        root_note=root, scale_name=scale)
    r["key"] = NOTE_NAMES[r["root_note"] % 12]
    return r


@mcp.tool(annotations=ADD)
async def ableton_create_clip(track: Track, slot: int = 0, bars: float = 4, name: str | None = None,
                              replace: bool = False, confirm: bool = False) -> dict:
    """Crea un clip MIDI vacio en la vista Session (hueco = escena, 0..). Solo si el usuario pide Session:
    para producir usa ableton_arrange_clip. bars en compases de 4/4.
    replace=True borra el clip que haya en ese hueco y pide confirm=True: sin el no hace nada y devuelve lo que haria."""
    if replace and not confirm:
        return _sin_confirmar("reemplazar el clip del hueco", track=await _track_name(track), slot=slot)
    return await call_live("create_clip", track=track, slot=slot, length=bars * 4, name=name, replace=replace)


@mcp.tool(annotations=ADD)
async def ableton_add_notes(track: Track, slot: int, notes: list[dict], clear: bool = False,
                            confirm: bool = False) -> dict:
    """Escribe notas en un clip MIDI. notes: [{pitch, start, duration, velocity}] con tiempos en beats
    (1 = negra, 0.25 = semicorchea). Pista con Simpler (un sonido por pista): pitch 60 = sample a su tono.
    En un Drum Rack: 36 kick, 38 snare, 39 clap, 42 hat cerrado, 46 hat abierto. clear=True borra antes las notas y pide confirm=True: sin el no hace nada y devuelve lo que haria."""
    if clear and not confirm:
        n = len((await call_live("get_notes", track=track, slot=slot))["notes"])
        return _sin_confirmar("borrar las notas del clip y escribir las nuevas", track=await _track_name(track),
                              slot=slot, notas_que_se_borran=n, notas_nuevas=len(notes))
    return await call_live("add_notes", track=track, slot=slot, notes=notes, clear=clear)


@mcp.tool(annotations=READ)
async def ableton_get_notes(track: Track, slot: int) -> dict:
    """Notas de un clip MIDI (pitch, start, duration, velocity), su duracion y zona de loop en beats."""
    return await call_live("get_notes", track=track, slot=slot)


@mcp.tool(annotations=WRITE)
async def ableton_clip_props(track: Track, slot: int, name: str | None = None, bars: float | None = None) -> dict:
    """Renombra un clip o cambia su duracion de loop (bars en compases de 4/4)."""
    return await call_live("clip_props", track=track, slot=slot, name=name,
                           length=None if bars is None else bars * 4)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                      openWorldHint=False))
async def ableton_delete_clip(track: Track, slot: int, confirm: bool = False) -> dict:
    """Borra un clip (Ctrl+Z en Live lo recupera).
    Sin confirm=True no hace nada y devuelve lo que haria: ensenaselo al usuario y repite con confirm=True."""
    if not confirm:
        return _sin_confirmar("borrar clip", track=await _track_name(track), slot=slot)
    return await call_live("delete_clip", track=track, slot=slot)


@mcp.tool(annotations=WRITE)
async def ableton_play(track: Track | None = None, slot: int | None = None, stop: bool = False,
                       from_bar: float | None = None) -> dict:
    """Reproduce: con track y slot lanza ese clip de Session; from_bar (1 = inicio) para los clips de Session
    y toca el Arrangement desde ese compas; sin nada arranca el transporte. stop=True para todo."""
    pos = None if from_bar is None else (from_bar - 1) * 4
    return await call_live("play", track=track, slot=slot, stop=stop, arrangement=pos)


# ---------- arrangement (linea de tiempo) ----------
@mcp.tool(annotations=WRITE)
async def ableton_arrange_clip(track: Track, bar: float, bars: float, notes: list[dict], name: str | None = None,
                               confirm: bool = False) -> dict:
    """Dibuja un clip MIDI en el Arrangement desde el compas `bar` (1 = inicio) con `bars` compases de 4/4.
    notes como en ableton_add_notes, con start en beats relativo al inicio del clip (puede pasar de 16).
    Si el tramo pisa clips de esa pista, los borra y pide confirm=True: sin el no hace nada y devuelve cuales."""
    start, end = (bar - 1) * 4, (bar - 1 + bars) * 4
    if not confirm:
        pisa = [c for c in await call_live("arrange_list", track=track) if c["start"] < end and c["end"] > start]
        if pisa:
            return _sin_confirmar("borrar los clips que pisa el nuevo", track=await _track_name(track), clips=pisa)
    return await call_live("arrange_clip", track=track, start=start, length=bars * 4, notes=notes, name=name)


@mcp.tool(annotations=WRITE)
async def ableton_arrange_automation(track: Track, device: str | int, param: str | int,
                                     points: list[dict]) -> dict:
    """Graba automatizacion en el Arrangement en tiempo real: reproduce desde un compas antes del primer punto
    hasta el ultimo, tarda lo que dure el tramo (recording_seconds) y al acabar para el transporte solo; no
    lances otra hasta que termine. Para escribirla sin reproducir usa ableton_write_automation. device: indice o nombre, o "mixer" con param "volume", "pan", "send 0".
    points: [{"bar": compas (1 = inicio, admite decimales), "display": "-12 dB" | "800 Hz"} o {"bar", "value"}];
    rampa lineal entre puntos. Mira los parametros antes con ableton_device_params."""
    pts = [{**{k: v for k, v in x.items() if k != "bar"}, "beat": (x["bar"] - 1) * 4} for x in points]
    return await call_live("arrange_automation", track=track, device=device, param=param, points=pts)


@mcp.tool(annotations=WRITE)
async def ableton_clip_automation(track: Track, slot: int, device: str | int, param: str | int, points: list[dict],
                                  clear: bool = False) -> dict:
    """Escribe la automatizacion de un clip de Session directo en su envolvente, sin reproducir.
    points: [{"beat": beat relativo al clip, "display": "-12 dB"} o {"beat", "value"}], rampa lineal.
    device/param como en ableton_arrange_automation. clear=True borra antes la envolvente de ese parametro."""
    return await call_live("clip_automation", track=track, slot=slot, device=device, param=param,
                           points=points, clear=clear)


@mcp.tool(annotations=READ)
async def ableton_arrange_list(track: int | str) -> list:
    """Clips del Arrangement de una pista: nombre, start y end en beats (compas = beats/4 + 1); file en los de audio."""
    return await call_live("arrange_list", track=track)


async def _song_end() -> float:
    """Beat donde acaba el ultimo clip del Arrangement en pistas sin mute (la referencia y Master Rec quedan fuera)."""
    ends = [c["end"] for t in await call_live("list_tracks") if isinstance(t["ref"], int) and not t["mute"]
            for c in await call_live("arrange_list", track=t["ref"])]
    return max(ends, default=0.0)


@mcp.tool(annotations=WRITE)
async def ableton_record_master(from_bar: float = 1, bars: float | None = None) -> dict:
    """Graba la salida del master (con su cadena: limitador incluido) en la pista de audio 'Master Rec' del
    Arrangement, por la entrada Resampling, sin exportar. Live graba en tiempo real: tarda recording_seconds;
    no lances otra grabacion hasta que acabe. Despues ableton_arrange_list(index devuelto) da el
    file del clip: pasalo a ableton_analyze_audio (LUFS, true peak) o ableton_compare_reference.
    Live bloquea el wav hasta cerrar el set (guardar no basta): despues llama a ableton_reload_set antes de medir.
    Al acabar la pista queda muteada para que la toma no se sume al master.
    Sin bars graba hasta el final del ultimo clip (cancion entera con from_bar=1)."""
    start = (from_bar - 1) * 4
    end = start + bars * 4 if bars else await _song_end()
    if end <= start:
        raise ToolError("No hay clips en el Arrangement despues del compas %s" % from_bar)
    return await call_live("record_master", start=start, end=end)


# Guarda (Ctrl+S hasta que el titulo pierda el '*'), cierra Live y reabre el set. Probado a mano el 2026-11-12.
RELOAD_PS = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8  # el servidor lo lee como utf-8 (sets con acentos)
$dir = $args[0]
$p = Get-Process 'Ableton Live 1*' -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | Select-Object -First 1
if (-not $p) { throw 'Live no esta abierto' }
$name = ($p.MainWindowTitle -split ' - Ableton Live')[0].TrimEnd('*')
$als = Join-Path $dir "$name.als"
if (-not (Test-Path -LiteralPath $als)) { throw "No encuentro $als : guarda el set con nombre en esa carpeta" }
$sh = New-Object -ComObject WScript.Shell
for ($i = 0; $i -lt 6; $i++) {
  $p.Refresh(); if ($p.MainWindowTitle -notmatch '\*') { break }
  [void]$sh.AppActivate($p.Id); Start-Sleep -Milliseconds 500; $sh.SendKeys('^s'); Start-Sleep 2
}
$p.Refresh(); if ($p.MainWindowTitle -match '\*') { throw 'No pude guardar el set: el titulo sigue con *' }
[void]$p.CloseMainWindow()
if (-not $p.WaitForExit(90000)) { throw 'Live no se cerro en 90 s (hay un dialogo abierto?)' }
Start-Process -FilePath $als
Write-Output $als
'''

# shortcut: Cmd+S y Cmd+Q por System Events (la primera vez macOS pide permiso de Accesibilidad para la terminal);
# si quedan cambios sin guardar, el dialogo de Live frena el cierre y se avisa en vez de reintentar como en Windows.
MAC_SAVE_QUIT = '''tell application "System Events" to tell (first application process whose name is "Live")
  set frontmost to true
  delay 0.5
  keystroke "s" using command down
  delay 3
  keystroke "q" using command down
end tell'''


async def _reload_mac(project: str) -> str:
    name = await asyncio.to_thread(_set_name)
    if not name:
        raise ToolError("No veo el nombre del set en la ventana de Live: guardalo con nombre (Cmd+S)")
    als = os.path.join(project, name + ".als")
    if not os.path.isfile(als):
        raise ToolError("No encuentro %s : guarda el set con nombre en esa carpeta" % als)
    r = await asyncio.to_thread(subprocess.run, ["osascript", "-e", MAC_SAVE_QUIT], capture_output=True, text=True)
    if r.returncode:
        raise ToolError("No pude guardar y cerrar Live (falta permiso de Accesibilidad?): %s" % r.stderr.strip())
    for _ in range(90):
        await asyncio.sleep(1)
        if (await asyncio.to_thread(subprocess.run, ["pgrep", "-x", "Live"], capture_output=True)).returncode:
            break
    else:
        raise ToolError("Live no se cerro en 90 s (hay un dialogo abierto?)")
    await asyncio.to_thread(subprocess.run, ["open", als], check=True)
    return als


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                      openWorldHint=False))
async def ableton_reload_set(confirm: bool = False) -> dict:
    """Guarda el set, cierra Live y lo reabre para que suelte los wav recien grabados (Live los bloquea
    hasta cerrar el set; guardar no basta). Usalo despues de ableton_record_master y antes de medir.
    Tarda 30-120 s y Live desaparece un momento: avisa al usuario. Devuelve la ultima toma lista para medir.
    Sin confirm=True no hace nada y devuelve lo que haria. Si el usuario pidio mezclar, masterizar o una cancion
    entera, ese pedido ya lo aprueba: pasa confirm=True."""
    rec = next((t for t in await call_live("list_tracks") if t["name"] == "Master Rec"), None)
    files = [c["file"] for c in await call_live("arrange_list", track=rec["ref"])] if rec else []
    files = [f for f in files if os.path.isfile(f)]
    if not files:
        raise ToolError("No hay tomas en 'Master Rec': graba antes con ableton_record_master")
    take = max(files, key=os.path.getmtime)
    project = os.path.dirname(os.path.dirname(os.path.dirname(take)))  # <proyecto>\Samples\Recorded\toma.wav
    if not confirm:
        return _sin_confirmar("guardar el set encima, cerrar Live y reabrirlo", proyecto=project, toma=take)
    if MAC:
        als = await _reload_mac(project)
    else:
        proc = await asyncio.create_subprocess_exec(
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            "& {%s} '%s'" % (RELOAD_PS, project.replace("'", "''")),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), 150)
        if proc.returncode:
            raise ToolError("No pude reabrir Live: %s" % err.decode(errors="replace").strip().splitlines()[0])
        als = out.decode(errors="replace").strip()
    for _ in range(90):  # Live tarda en cargar el set y el Remote Script
        await asyncio.sleep(2)
        try:
            await call_live("ping")
            break
        except ToolError:
            pass
    else:
        raise ToolError("Live se reabrio pero AbletonClaude no responde despues de 3 minutos")
    return {"set": als, "toma": take}


SAVE_PS = r'''
$ErrorActionPreference = 'Stop'
$p = Get-Process 'Ableton Live 1*' -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | Select-Object -First 1
if (-not $p) { throw 'Live no esta abierto' }
$sh = New-Object -ComObject WScript.Shell
for ($i = 0; $i -lt 6; $i++) {
  $p.Refresh(); if ($p.MainWindowTitle -notmatch '\*') { break }
  [void]$sh.AppActivate($p.Id); Start-Sleep -Milliseconds 500; $sh.SendKeys('^s'); Start-Sleep 2
}
$p.Refresh(); if ($p.MainWindowTitle -match '\*') { throw 'No pude guardar el set: el titulo sigue con *' }
if ($args[0] -eq 'close') {
  [void]$p.CloseMainWindow()
  if (-not $p.WaitForExit(90000)) { throw 'Live no se cerro en 90 s (hay un dialogo abierto?)' }
}
'''


async def _save_live(close: bool = False) -> None:
    proc = await asyncio.create_subprocess_exec(
        "powershell", "-NoProfile", "-NonInteractive", "-Command", "& {%s} '%s'" % (SAVE_PS, "close" if close else ""),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), 120)
    if proc.returncode:
        raise ToolError("No pude guardar%s: %s" % (" y cerrar Live" if close else "",
                        (err.decode(errors="replace").strip().splitlines() or ["?"])[0]))


def _find_als(name: str, since: float) -> str:
    """Ruta del set recien guardado: el '<name>.als' modificado despues de `since` en las carpetas del usuario."""
    home = os.path.expanduser("~")
    roots = [os.path.join(home, d) for d in os.listdir(home)
             if d in ("Desktop", "Documents", "Music", "Escritorio") or d.startswith("OneDrive")]
    hits = []
    for root in roots:
        base = root.count(os.sep)
        for dp, dns, fns in os.walk(root):
            if dp.count(os.sep) - base >= 6:
                dns[:] = []
            if name + ".als" in fns:
                f = os.path.join(dp, name + ".als")
                if os.path.getmtime(f) >= since - 2:
                    hits.append(f)
    if len(hits) != 1:
        raise ToolError("No encuentro un unico '%s.als' recien guardado (%d candidatos)" % (name, len(hits)))
    return hits[0]


async def _wait_live() -> None:
    for _ in range(90):  # Live tarda en cargar el set y el Remote Script
        await asyncio.sleep(2)
        try:
            await call_live("ping")
            return
        except ToolError:
            pass
    raise ToolError("Live se reabrio pero AbletonClaude no responde despues de 3 minutos")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                      openWorldHint=False))
async def ableton_write_automation(items: list[dict], confirm: bool = False) -> dict:
    """Escribe automatizacion del Arrangement directo en la envolvente, sin reproducir la cancion.
    items: [{"track", "device", "param", "points": [{"bar", "display" o "value"}]}] como en
    ableton_arrange_automation (device "mixer" con param "volume"/"pan"/"send 0"). El tramo entre el primer y el
    ultimo punto se reemplaza (rampa lineal); fuera de el queda lo que habia.
    Como la API de Live no deja escribirla, guarda el set (una vez por item), lo cierra, edita el .als y lo reabre:
    tarda 30-120 s y Live desaparece un momento; avisa al usuario. Antes copia el .als a la carpeta Backup del
    proyecto. Solo Windows por ahora. Sin confirm=True no hace nada y devuelve lo que haria."""
    if MAC:  # shortcut: falta probar guardar/cerrar/reabrir en Mac con este flujo; usar arrange_automation alli
        raise ToolError("ableton_write_automation solo esta probado en Windows: usa ableton_arrange_automation")
    name = await asyncio.to_thread(_set_name)
    if not name:
        raise ToolError("El set no tiene nombre: pide al usuario que lo guarde con Ctrl+S")
    if not items:
        raise ToolError("items vacio")
    if not confirm:
        return _sin_confirmar("guardar el set encima, cerrarlo, escribir la automatizacion en el .als y reabrirlo",
                              set=name, items=[{k: x.get(k) for k in ("track", "device", "param")} for x in items])
    t0 = time.time()
    await _save_live()
    als = await asyncio.to_thread(_find_als, name, t0)
    tmp = os.path.join(os.path.dirname(als), "Backup")
    os.makedirs(tmp, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = os.path.join(tmp, "%s antes de automatizar %s.als" % (name, stamp))
    shutil.copy2(als, backup)
    probes = []
    for n, it in enumerate(items):
        pts = [{**{k: v for k, v in x.items() if k != "bar"}, "beat": (x["bar"] - 1) * 4} for x in it["points"]]
        if len(pts) < 2:
            raise ToolError("item %d: hacen falta al menos dos puntos" % n)
        info = await call_live("param_probe", track=it["track"], device=it["device"], param=it["param"], points=pts)
        try:
            await _save_live()
            probe_file = os.path.join(tmp, "%s testigo %d %s.als" % (name, n, stamp))
            shutil.copy2(als, probe_file)
        finally:
            await call_live("param_probe", track=it["track"], device=it["device"], param=it["param"], points=pts,
                            restore=info["orig"])
        probes.append((info, probe_file))
    await _save_live(close=True)
    done = []
    try:
        tree = await asyncio.to_thread(alsauto.load, als)
        for info, probe_file in probes:
            tid, sx, ox = alsauto.find_target(await asyncio.to_thread(alsauto.load, probe_file), tree)
            pts = alsauto.xml_values(info, sx, ox)
            alsauto.write_envelope(tree, tid, pts)
            done.append({"track": info["track"], "param": info["param"],
                         "desde": info["points"][0]["display"], "hasta": info["points"][-1]["display"],
                         "compases": [pts[0][0] / 4 + 1, pts[-1][0] / 4 + 1]})
        await asyncio.to_thread(alsauto.save, tree, als)
    except Exception as e:
        os.startfile(als)  # reabre el set sin tocar
        await _wait_live()
        raise ToolError("No escribi nada (el set se reabrio como estaba): %s" % e)
    finally:
        for _, f in probes:
            os.remove(f)  # copias temporales que creo esta herramienta
    os.startfile(als)
    await _wait_live()
    return {"set": als, "respaldo": backup, "escrito": done}


@mcp.tool(annotations=READ)
async def ableton_plugin_presets(track: Track, device: int | str, select: int | str | None = None) -> dict:
    """Presets (programas) que expone un plugin VST/AU y el elegido; select = indice o nombre para cambiarlo.
    Muchos plugins (Serum) guardan sus presets en archivos propios y aqui solo exponen 1 programa: para esos
    usa ableton_load_preset."""
    return await call_live("plugin_presets", track=track, device=device, select=select)


@mcp.tool(annotations=WRITE)
async def ableton_load_preset(track: Track, device: int | str, name: str | None = None,
                              ruta: str | None = None) -> dict:
    """Carga un preset sobre un plugin o dispositivo que ya esta en la pista (como arrastrarlo encima).
    name: busca en el Browser de Live (presets .vstpreset/.adv/.fxp que Live lista). ruta: ruta completa de un archivo
    de preset (.fxp, .vstpreset, .adv) dentro de una carpeta de Places, como en ableton_load_sample."""
    if ruta:
        ruta = os.path.normpath(ruta)
        for root, folder in _user_folders().items():
            if ruta.lower().startswith(root.lower() + os.sep):
                return await call_live("load_preset", track=track, device=device, name=os.path.basename(ruta),
                                       root=folder, parts=os.path.relpath(ruta, root).split(os.sep))
        raise ToolError("El preset tiene que estar en una carpeta de Places de Live: %s" % list(_user_folders()))
    if not name:
        raise ToolError("Pasa name o ruta")
    return await call_live("load_preset", track=track, device=device, name=name)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                      openWorldHint=False))
async def ableton_arrange_clear(track: int | str, from_bar: float | None = None, to_bar: float | None = None,
                                confirm: bool = False) -> dict:
    """Borra clips del Arrangement de una pista (todos, o los que toquen el tramo de compases). Ctrl+Z los recupera.
    Sin confirm=True no hace nada y devuelve lo que haria: ensenaselo al usuario y repite con confirm=True."""
    if not confirm:
        a = -1e9 if from_bar is None else (from_bar - 1) * 4
        b = 1e9 if to_bar is None else (to_bar - 1) * 4
        return _sin_confirmar("borrar clips del Arrangement", track=await _track_name(track),
                              clips=[c for c in await call_live("arrange_list", track=track)
                                     if c["end"] > a and c["start"] < b])
    return await call_live("arrange_clear", track=track,
                           start=None if from_bar is None else (from_bar - 1) * 4,
                           end=None if to_bar is None else (to_bar - 1) * 4)


# ---------- sonidos: samples de las carpetas del usuario ----------
def _user_folders() -> dict:
    """{ruta: nombre en Places} desde el Library.cfg mas reciente de Live."""
    txt = livepaths.library_cfg()
    return {os.path.normpath(p): n for p, n in re.findall(r'<UserFolderInfo Id="\d+" Path="([^"]+)" DisplayName="([^"]*)"', txt)}


# orden = prioridad dentro de un mismo nombre: "vocal_shot_wrd_kick" es vocal, "synth_bass" es bass
TIPOS = [
    ("vocal", {"vocal", "vocals", "vox", "voc", "acapella", "wrd", "phrs", "chant", "laugh", "laughs", "spoken"}),
    ("fx", {"fx", "sfx", "riser", "risers", "impact", "impacts", "sweep", "uplifter", "downlifter", "noise", "fxs", "efx", "efxlp",
            "buildup"}),
    ("kick", {"kick", "kicks", "kik", "bd"}),
    ("clap", {"clap", "claps", "snap", "snaps"}),
    ("snare", {"snare", "snares", "snr", "rim", "rimshot"}),
    ("hat", {"hat", "hats", "hihat", "hihats", "hh", "chh", "ohh", "openhat"}),
    ("cymbal", {"crash", "ride", "cymbal"}),
    ("perc", {"perc", "percs", "percussion", "tom", "toms", "shaker", "conga", "bongo", "tambourine", "cowbell", "top",
              "tops", "prc", "prclp"}),
    ("bass", {"bass", "sub", "808", "reese"}),
    ("synth", {"synth", "chord", "chords", "pad", "pads", "lead", "piano", "keys", "stab", "stabs", "arp", "pluck",
               "melody", "melodic", "hook", "hooks", "guitar", "syn", "synlp", "brass", "organ",
               "melodies", "music"}),
    ("drums", {"drum", "drums", "drm", "drmlp", "drumloop", "drumloops", "break", "breaks", "fill", "fills"}),
]
_KEY = re.compile(r"^([a-g][#b]?)(m|min|minor|maj|major)?$")
_index: list | None = None


def _classify(rel: str) -> dict:
    """Tipo, loop, bpm y tonalidad a partir de la ruta relativa (nombre primero, luego carpetas de dentro afuera)."""
    levels = [[t.rstrip("0123456789") or t for t in re.findall(r"[a-z0-9#]+", p)] for p in os.path.splitext(rel.lower())[0].split(os.sep)]
    tipo = "otro"
    for toks in reversed(levels):
        tipo = next((t for t, kw in TIPOS if kw & set(toks)), None)
        if tipo:
            if tipo == "hat":
                tipo = "hat_open" if {"open", "oh", "ohh", "openhat"} & set(toks) else "hat_closed"
            break
    tipo = tipo or "otro"
    name = levels[-1]
    loop = any("loop" in t or t in {"lp", "lps", "fill", "fills"} for toks in levels for t in toks)
    bpm = next((int(m.group(1)) for m in [re.match(r"^(\d{2,3})(bpm)?$", t) for t in name] if m and 60 <= int(m.group(1)) <= 200), None)
    key = next((m.group(1).upper() + ("m" if m.group(2) in ("m", "min", "minor") else "") for m in map(_KEY.match, name) if m), None)
    return {"tipo": tipo, "loop": loop, "bpm": bpm, "key": key}


def _sample_index(force: bool = False) -> list:
    """Escanea una vez por sesion todas las carpetas de Places y clasifica cada sample."""
    global _index
    if _index is None or force:
        idx = []  # se asigna al final: una llamada a mitad de escaneo no ve la lista a medias
        for root in _user_folders():
            for dirpath, _, files in os.walk(root):
                for f in files:
                    if f.lower().endswith(AUDIO_EXT):
                        path = os.path.join(dirpath, f)
                        rel = os.path.relpath(path, root)
                        lib = rel.split(os.sep)[0] if os.sep in rel else os.path.basename(root)
                        idx.append({"ruta": path, "libreria": lib, **_classify(rel)})
        _index = idx
    return _index


def _library_summary() -> dict:
    idx = _sample_index()
    por_tipo, libs = {}, {}
    for s in idx:
        k = s["tipo"] + ("_loop" if s["loop"] else "")
        por_tipo[k] = por_tipo.get(k, 0) + 1
        libs[s["libreria"]] = libs.get(s["libreria"], 0) + 1
    return {"total": len(idx), "por_tipo": dict(sorted(por_tipo.items())),
            "librerias": dict(sorted(libs.items(), key=lambda kv: -kv[1]))}


_secs: dict = {}
SHOT_MAX = 3.0  # un golpe de kick/bajo/perc mas largo es casi seguro un loop sin "loop" en el nombre
LONG_OK = {"vocal", "fx", "cymbal", "otro"}


def _wav_seconds(path: str) -> float | None:
    """Duracion leyendo solo la cabecera RIFF (byte rate y tamano de 'data'). None si no es wav legible."""
    if path not in _secs:
        d = None
        try:
            with open(path, "rb") as f:
                if f.read(12)[8:] == b"WAVE":
                    rate = None
                    while (h := f.read(8)) and len(h) == 8:
                        cid, size = h[:4], int.from_bytes(h[4:], "little")
                        if cid == b"fmt ":
                            rate = int.from_bytes(f.read(size)[8:12], "little")
                        elif cid == b"data":
                            d = size / rate if rate else None
                            break
                        else:
                            f.seek(size + (size & 1), 1)
        except OSError:
            pass
        _secs[path] = d
    return _secs[path]


def _is_loop(s: dict) -> bool:
    if s["loop"] or s["tipo"] in LONG_OK:
        return s["loop"]
    d = _wav_seconds(s["ruta"])
    return d is not None and d > SHOT_MAX


@mcp.tool(annotations=READ)
async def ableton_scan_samples() -> dict:
    """Reescanea las carpetas de Places (si el usuario anadio librerias) y devuelve el resumen por tipo y libreria."""
    _sample_index(force=True)
    return _library_summary()


@mcp.tool(annotations=READ)
async def ableton_find_samples(query: str = "", tipo: str | None = None, loops: bool = False,
                               bpm: int | None = None, limit: int = 30) -> list:
    """Busca samples ya clasificados. tipo: kick, clap, snare, hat_closed, hat_open, cymbal, perc, bass, synth,
    vocal, fx, drums (loops/fills de bateria completa), otro. query filtra por palabras en la ruta ('tech house', 'toolroom'). loops=False solo one-shots,
    True solo loops (un golpe de mas de 3 s cuenta como loop). seg = duracion. bpm filtra loops a +-2. Prioriza los generos del perfil."""
    words = query.lower().split()
    generos = [g.lower() for g in _load(PROFILE, {}).get("generos", [])]
    hits = [s for s in _sample_index()
            if (tipo is None or s["tipo"] == tipo)
            and (bpm is None or (s["bpm"] and abs(s["bpm"] - bpm) <= 2))
            and all(w in s["ruta"].lower() for w in words) and _is_loop(s) == loops]
    hits.sort(key=lambda s: -sum(g in s["ruta"].lower() for g in generos))
    out = []
    for s in hits[:limit]:
        d = _wav_seconds(s["ruta"])
        out.append({**{k: v for k, v in s.items() if v is not None}, "loop": loops,
                    **({"seg": round(d, 2)} if d else {})})
    return out


@mcp.tool(annotations=ADD)
async def ableton_load_sample(track: Track, ruta: str, pad: int | None = None) -> dict:
    """Carga un sample en una pista MIDI. Sin pad (lo normal: un sonido por pista): crea un Simpler (toca la
    nota 60). Con pad (36 kick, 39 clap, 42 hat cerrado, 46 hat abierto): lo pone en ese pad de un Drum Rack,
    creandolo si falta; solo si el usuario pide un Drum Rack."""
    ruta = os.path.normpath(ruta)
    for root, name in _user_folders().items():
        if ruta.lower().startswith(root.lower() + os.sep):
            parts = os.path.relpath(ruta, root).split(os.sep)
            try:
                return await call_live("load_sample", track=track, root=name, parts=parts, pad=pad)
            except ToolError as e:
                if pad is None or "No hay Drum Rack" not in str(e):
                    raise
                await call_live("load_device", track=track, name="Drum Rack", source="instruments")
                return await call_live("load_sample", track=track, root=name, parts=parts, pad=pad)
    raise ToolError("El sample tiene que estar en una carpeta de Places de Live: %s" % list(_user_folders()))


# ---------- perfil y onboarding ----------
def _safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .")  # igual que batch_presets.safe_name


def _load(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save_profile(p: dict) -> None:
    os.makedirs(HOME, exist_ok=True)
    tmp = PROFILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PROFILE)  # atomico: un corte no deja el perfil a medias


def _inventory() -> dict:
    """Plugins con Rack generado y probado en Live, por categoria VST3; el resto en no_usar."""
    tests = _load(os.path.join(HOME, "rack_tests.json"), {})
    ready: dict[str, list] = {}
    bad = []
    for row in _load(os.path.join(HOME, "plugins.json"), []):
        if row.get("status") != "ok":
            continue
        st = tests.get(_safe(row["name"]), {}).get("status", "sin probar")
        if st == "ok" or st == "sin parametro movible":  # los medidores no tienen nada que mover
            cat = row.get("sub", "").replace("Fx|", "").replace("Fx", "") or "Otros"
            ready.setdefault(cat, []).append(row["name"])
        else:
            bad.append({"plugin": row["name"], "estado": st})
    return {"plugins_listos": ready, "no_usar": bad}


TESTS = os.path.join(HOME, "rack_tests.json")
SKIP_PARAMS = ("device on", "bypass")


async def _test_rack(name: str) -> dict:
    """Carga el Rack en una pista temporal, mueve un parametro y mira si el valor visible cambia."""
    t = (await call_live("create_track", kind="audio", name="Claude test"))["index"]
    try:
        await call_live("load_device", track=t, name=name, source="user_library")
        for _ in range(40):  # load_item es asincrono en Live
            if (await call_live("list_tracks"))[t]["devices"]:
                break
            await asyncio.sleep(0.5)
        else:
            return {"status": "no carga"}
        d = await call_live("device_params", track=t, device=0, limit=200)  # el Rack expone como mucho 128
        ps = [p for p in d["params"] if p["name"].lower() not in SKIP_PARAMS and p["max"] > p["min"]]
        p = next((p for p in ps if not p["quantized"]), ps[0] if ps else None)
        if p is None:
            return {"device": d["device"], "class": d["class"], "status": "sin parametro movible"}
        v = p["min"] + (p["max"] - p["min"]) * (0.25 if p["value"] > (p["min"] + p["max"]) / 2 else 0.75)
        await call_live("set_device_param", track=t, device=0, param=p["index"], value=v)
        after = (await call_live("device_params", track=t, device=0, offset=p["index"], limit=1))["params"][0]["display"]
        return {"device": d["device"], "class": d["class"], "params": d["total"], "param": p["name"],
                "antes": p["display"], "despues": after,
                "status": "ok" if after != p["display"] else "el parametro no se mueve"}
    finally:
        if (await call_live("list_tracks"))[t]["name"] == "Claude test":  # no borrar una pista del usuario
            await call_live("delete_track", track=t)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                      openWorldHint=False))
async def ableton_scan_plugins(reescanear: bool = False, confirm: bool = False) -> dict:
    """Primer paso de una instalacion nueva: escanea los VST3, genera su Rack en Claude Presets y prueba cada uno
    en Live (pista temporal 'Claude test' que se borra). Tarda minutos; usa un set vacio. Si Live se cierra con un
    plugin, vuelve a llamarla: ese plugin queda en no_usar y sigue con el resto. reescanear=True rehace el escaneo,
    sobrescribe los Racks y pide confirm=True: sin el no hace nada y devuelve lo que haria."""
    if reescanear and not confirm:
        return _sin_confirmar("reescanear todos los VST3, sobrescribir sus Racks en Claude Presets y volver a probarlos",
                              carpeta=PRESETS)
    if reescanear or not os.path.exists(os.path.join(HOME, "plugins.json")):
        proc = await asyncio.create_subprocess_exec(sys.executable, os.path.join(os.path.dirname(__file__),
                                                                                 "batch_presets.py"),
                                                    stdout=asyncio.subprocess.DEVNULL)
        await proc.wait()
    tests = _load(TESTS, {})
    for k, v in tests.items():
        if v.get("status") == "probando":  # la ultima vez Live se cerro con este plugin
            tests[k] = {"status": "cierra Live"}
    names = [_safe(r["name"]) for r in _load(os.path.join(HOME, "plugins.json"), []) if r.get("status") == "ok"]
    for name in names:
        if name in tests and not reescanear:
            continue
        familia = " ".join(name.split()[:2])
        if any(" ".join(k.split()[:2]) == familia and v["status"].startswith("cierra Live") for k, v in tests.items()):
            tests[name] = {"status": "cierra Live (misma familia)"}  # no tumbar Live una vez por cada Ozone
            continue
        tests[name] = {"status": "probando"}
        _save_json(TESTS, tests)  # si Live se cae aqui, la marca dice que plugin fue
        t0 = time.time()
        try:
            tests[name] = dict(await _test_rack(name), s=round(time.time() - t0, 1))
        except ToolError as e:
            if "No conecto" in str(e) or "cerro la conexion" in str(e):
                tests[name] = {"status": "cierra Live"}
                _save_json(TESTS, tests)
                raise ToolError("Live se cerro al cargar '%s'. Abre Live y vuelve a llamar a ableton_scan_plugins: "
                                "sigue donde quedo." % name)
            tests[name] = {"status": "error: %s" % e}
        _save_json(TESTS, tests)
    _save_json(TESTS, tests)  # tambien las marcas de familia y de 'probando'
    return _inventory()


def _save_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


@mcp.tool(annotations=READ)
async def ableton_get_profile() -> dict:
    """Perfil del usuario (nombre, generos, bpm, artistas, referencias) y los plugins listos para usar, por categoria."""
    p = _load(PROFILE, {})
    falta = [k for k in ("nombre", "generos", "bpm", "artistas", "referencias") if not p.get(k)]
    inv = _inventory()
    sin_probar = sum(1 for x in inv["no_usar"] if x["estado"] in ("sin probar", "probando"))
    return {"plugins_pendientes": not os.path.exists(os.path.join(HOME, "plugins.json")) or sin_probar > 0,
            "configurado": not falta, "falta": falta, "perfil": p, "set_abierto": await asyncio.to_thread(_set_name),
            **inv, "samples": _library_summary()}


def _set_name() -> str | None:
    """Nombre del set abierto, del titulo de la ventana de Live ('Nombre* - Ableton Live 12 Suite').
    None si Live esta cerrado, no es Windows ni Mac o el set no tiene nombre todavia."""
    if MAC:
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to get name of front window of '
                            '(first application process whose name is "Live")'],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif os.name == "nt":
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; (Get-Process 'Ableton Live 1*' "
                            "-ErrorAction SilentlyContinue | ? MainWindowTitle | select -First 1).MainWindowTitle"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        return None
    name = r.stdout.strip().split(" - Ableton Live")[0].rstrip("*").strip()
    return None if name.lower() in ("", "untitled", "sin título", "sin titulo") else name


@mcp.tool(annotations=WRITE)
async def ableton_save_project(resumen: str, pendiente: str = "", nombre: str | None = None) -> dict:
    """Apunta en que va un proyecto para retomarlo otro dia. resumen: que se hizo (genero, bpm, tonalidad, que
    suena ya). pendiente: el siguiente paso. nombre: por defecto el del set abierto en Live; si el set no tiene
    nombre, pide al usuario que lo guarde (Ctrl+S) o pasa uno. Reemplaza la nota anterior del mismo proyecto."""
    nombre = nombre or await asyncio.to_thread(_set_name)
    if not nombre:
        raise ToolError("El set no tiene nombre: pide al usuario que lo guarde con Ctrl+S (Cmd+S en Mac) o pasa nombre")
    p = _load(PROFILE, {})
    projs = [x for x in p.get("proyectos", []) if x["nombre"].lower() != nombre.lower()]
    projs.append({"nombre": nombre, "fecha": time.strftime("%Y-%m-%d %H:%M"), "resumen": resumen, "pendiente": pendiente})
    p["proyectos"] = projs[-10:]  # el ultimo es el mas reciente
    _save_profile(p)
    return projs[-1]


@mcp.tool(annotations=WRITE)
async def ableton_set_profile(nombre: str | None = None, generos: list[str] | None = None,
                              bpm: str | None = None, artistas: list[str] | None = None,
                              notas: str | None = None) -> dict:
    """Guarda datos del perfil. Solo cambia lo que se pasa. bpm: el que eligio o un rango ('132' o '130-134').
    artistas: artistas de referencia de su sonido."""
    p = _load(PROFILE, {})
    for k, v in (("nombre", nombre), ("generos", generos), ("bpm", bpm), ("artistas", artistas), ("notas", notas)):
        if v is not None:
            p[k] = v
    p.setdefault("creado", time.strftime("%Y-%m-%d"))
    _save_profile(p)
    return p


@mcp.tool(annotations=ADD)
async def ableton_add_reference(ruta: str, nota: str = "") -> dict:
    """Anade un tema de referencia al perfil: enlace (YouTube, SoundCloud...) o archivo de audio local.
    Un enlace se mide al momento leyendo el stream, sin guardar el audio. nota: que te gusta de su mezcla."""
    ref = {"ruta": ruta, "nota": nota}
    if re.match(r"https?://", ruta):
        ref["titulo"], ref["medicion"] = await asyncio.to_thread(_measure_url, ruta)
    else:
        ruta = ref["ruta"] = os.path.abspath(os.path.expanduser(ruta))
        if not os.path.isfile(ruta):
            raise ToolError("No existe el archivo: %s" % ruta)
        if not ruta.lower().endswith(AUDIO_EXT):
            raise ToolError("No es un archivo de audio (%s)" % ", ".join(AUDIO_EXT))
    p = _load(PROFILE, {})
    refs = [r for r in p.get("referencias", []) if r["ruta"].lower() != ruta.lower()]
    refs.append(ref)
    p["referencias"] = refs
    p.setdefault("creado", time.strftime("%Y-%m-%d"))
    _save_profile(p)
    return {"referencias": refs}


# ---------- medicion ----------
def _measure(ruta: str) -> dict:
    try:
        return analysis.analyze(os.path.abspath(os.path.expanduser(ruta)))
    except FileNotFoundError:
        raise ToolError("No existe el archivo: %s" % ruta)
    except Exception as e:
        raise ToolError("No pude medir %s: %s" % (ruta, e))


def _measure_url(url: str) -> tuple[str, dict]:
    """Pide a yt-dlp la URL directa del audio y ffmpeg la mide en streaming: no queda archivo en disco.
    La URL directa caduca, por eso la medicion se guarda en el perfil."""
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "-f", "bestaudio/best", "--no-playlist",
                        "--print", "title", "--print", "urls", url],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines = r.stdout.strip().splitlines()
    if r.returncode or len(lines) < 2:
        raise ToolError("No pude abrir el enlace: %s" % ((r.stderr.strip().splitlines() or ["yt-dlp fallo"])[-1]))
    try:
        return lines[0], {**analysis.analyze(lines[1]), "archivo": url}
    except Exception as e:
        raise ToolError("No pude medir el audio del enlace: %s" % e)


@mcp.tool(annotations=READ)
async def ableton_analyze_audio(ruta: str) -> dict:
    """Mide un archivo de audio: LUFS integrado, LRA, true peak (dBTP), PLR, balance por bandas
    (dB respecto al total: sub, bajo, medios_bajos, medios, presencia, aire), correlacion L/R y ancho (side-mid dB)."""
    return await asyncio.to_thread(_measure, ruta)


@mcp.tool(annotations=READ)
async def ableton_compare_reference(ruta: str, referencia: int = 0) -> dict:
    """Mide una mezcla (archivo exportado) y la compara con una referencia del perfil (indice, 0 = la primera).
    Devuelve las dos mediciones, las diferencias (positivo = la mezcla tiene mas) y notas de que corregir."""
    refs = _load(PROFILE, {}).get("referencias", [])
    if not refs:
        raise ToolError("El perfil no tiene referencias. Anade una con ableton_add_reference.")
    if not 0 <= referencia < len(refs):
        raise ToolError("Solo hay %d referencias (indices 0..%d)" % (len(refs), len(refs) - 1))
    r = refs[referencia]
    mix, ref = await asyncio.gather(asyncio.to_thread(_measure, ruta),
                                    asyncio.to_thread(lambda: r.get("medicion") or _measure(r["ruta"])))
    return {"mezcla": mix, "referencia": ref, "diferencia": analysis.compare(mix, ref)}


@mcp.prompt(title="Mezcla en una orden", description="Mezcla el track abierto en Ableton de principio a fin.")
def mezclar() -> str:
    return MEZCLA


if __name__ == "__main__":
    import threading
    threading.Thread(target=_sample_index, daemon=True).start()  # escanea samples al conectar sin frenar el arranque
    mcp.run()
