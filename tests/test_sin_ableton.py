"""Prueba sin Ableton: stubs de Live, conversion de valores y viaje MCP -> socket -> Remote Script."""
import asyncio
import math
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# --- stubs de los modulos que solo existen dentro de Live ---
fw = types.ModuleType("_Framework")
cs = types.ModuleType("_Framework.ControlSurface")


class ControlSurface:
    def __init__(self, c): pass
    def show_message(self, m): pass
    def log_message(self, m): pass
    def disconnect(self): pass
    def schedule_message(self, delay, fn): fn()  # en la prueba, ejecutar al momento


cs.ControlSurface = ControlSurface
sys.modules.update({"_Framework": fw, "_Framework.ControlSurface": cs, "Live": types.ModuleType("Live")})
sys.path.insert(0, os.path.join(ROOT, "remote_script"))
sys.path.insert(0, os.path.join(ROOT, "server"))
import AbletonClaude as rs  # noqa: E402


class Param:
    """Imita un parametro de Live: valor interno 0..1, display segun funcion."""
    def __init__(self, name, fmt):
        self.name, self.min, self.max, self.value = name, 0.0, 1.0, 0.5
        self.is_quantized, self.is_enabled, self._fmt = False, True, fmt
    def str_for_value(self, v): return self._fmt(v)


def vol_fmt(v):  # curva tipo Live: 0 -> -inf, 0.85 -> 0 dB, 1 -> +6 dB
    if v <= 0: return "-inf dB"
    db = 6 * (v - 0.85) / 0.15 if v >= 0.85 else 40 * math.log10(v / 0.85)
    return "%.1f dB" % db


def freq_fmt(v):  # 10 Hz .. 30 kHz logaritmico, como un EQ
    f = 10 * (3000 ** v)
    return "%.2f kHz" % (f / 1000) if f >= 1000 else "%.1f Hz" % f


# 1. parseo
assert rs._parse_display("2.50 kHz") == 2500.0
assert rs._parse_display("-6.0 dB") == -6.0
assert rs._parse_display("-inf dB") == float("-inf")
assert rs._parse_display("C") is None

# 2. biseccion por valor visible
p = Param("Volume", vol_fmt)
assert rs.AbletonClaude._set_param(p, display="-6")["display"] == "-6.0 dB"
q = Param("Band 1 Frequency", freq_fmt)
assert rs.AbletonClaude._set_param(q, display="250 Hz")["display"] == "250.0 Hz"
assert rs.AbletonClaude._set_param(q, display="2.5 kHz")["display"] == "2.50 kHz"
# tiempos que cambian de ms a sec a mitad del rango (como el release de Pro-C 2)
rel = Param("Release", lambda v: "%.1f ms" % (10 * 500 ** v) if 10 * 500 ** v < 1000 else "%.3f sec" % (10 * 500 ** v / 1000))
assert rs.AbletonClaude._set_param(rel, display="100 ms")["display"] == "100.0 ms"
assert rs.AbletonClaude._set_param(rel, display="2 sec")["display"] == "2.000 sec"
# opciones de lista por texto (como Shape de Pro-Q 4)
shape = Param("Band 1 Shape", lambda v: ["Bell", "Low Shelf", "Low Cut", "High Shelf"][min(int(v * 4), 3)])
assert rs.AbletonClaude._set_param(shape, display="low cut")["display"] == "Low Cut"
try:
    rs.AbletonClaude._set_param(shape, display="Notch"); raise SystemExit("deberia fallar con opcion inexistente")
except ValueError as e:
    assert "Low Cut" in str(e), e
q.is_enabled = False
try:
    rs.AbletonClaude._set_param(q, value=0.3); raise SystemExit("deberia fallar con parametro bloqueado")
except ValueError:
    pass


# 3. viaje completo con una cancion falsa
class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)


class Clip:
    def __init__(self, length):
        self.name, self.length, self.loop_start, self.loop_end, self.end_marker, self.notes = "", length, 0.0, length, length, []
    def add_new_notes(self, specs): self.notes += [Obj(**s.__dict__) for s in specs]
    def get_notes_extended(self, p, ps, t, ts): return [n for n in self.notes if t <= n.start_time < t + ts]
    def remove_notes_extended(self, p, ps, t, ts): self.notes = []


class Slot:
    clip = None
    has_clip = property(lambda self: self.clip is not None)
    def create_clip(self, length): self.clip = Clip(length)
    def delete_clip(self): self.clip = None
    def fire(self): pass


sys.modules["Live"].Clip = Obj(MidiNoteSpecification=lambda **kw: Obj(**kw))
sys.modules["Live"].Application = Obj(get_application=lambda: Obj(view=Obj(show_view=lambda name: None)))


def track(name):
    mixer = Obj(volume=Param("Volume", vol_fmt), panning=Param("Pan", lambda v: "C"), sends=[])
    return Obj(name=name, mixer_device=mixer, devices=[], mute=False, solo=False, has_midi_input=True,
               output_meter_left=0.5, output_meter_right=0.7, clip_slots=[Slot()], arrangement_clips=[])


def _arr_clip(t, start, length):
    c = Clip(length); c.start_time, c.end_time = start, start + length
    t.arrangement_clips.append(c); return c


song = Obj(tempo=126.0, is_playing=False, current_song_time=4.0, tracks=[track("Kick"), track("Bass")], return_tracks=[],
           master_track=track("Main"), signature_numerator=4, signature_denominator=4, view=Obj(),
           root_note=0, scale_name="Major", loop=True)
for _t in song.tracks:
    _t.create_midi_clip = lambda st, ln, t=_t: _arr_clip(t, st, ln)
    _t.delete_clip = lambda c, t=_t: t.arrangement_clips.remove(c)
song.create_scene = lambda i: [t.clip_slots.append(Slot()) for t in song.tracks]
rs.PORT = 9988
os.environ["ABLETON_CLAUDE_PORT"] = "9988"
rs.HOST = "127.0.0.1"
rs.AbletonClaude.song = lambda self: song
surface = rs.AbletonClaude(None)
import json, tempfile  # noqa: E402,E401
TMP = tempfile.mkdtemp()
os.environ["ABLETON_CLAUDE_HOME"] = TMP
with open(os.path.join(TMP, "plugins.json"), "w") as f:
    json.dump([{"name": "Pro-Q 4", "sub": "Fx|EQ", "status": "ok"}, {"name": "Ozone 11 Imager", "sub": "Fx", "status": "ok"},
               {"name": "Serum", "sub": "Instrument", "status": "saltado: no es efecto"}], f)
with open(os.path.join(TMP, "rack_tests.json"), "w") as f:
    json.dump({"Pro-Q 4": {"status": "ok"}, "Ozone 11 Imager": {"status": "cierra Live"}}, f)
import server  # noqa: E402

# libreria de samples falsa: la clasificacion sale del nombre y de las carpetas
LIB = os.path.join(TMP, "LIB")
for rel in ["Pack/Words/hhvt_c_vocal_shot_wrd_kick.wav", "Pack/Kicks/Kick 01.wav",
            "Pack/Hats_Open/OH_02.wav", "Pack/Bass_Loops/synth_bass_loop_125_Fm.wav", "Pack/notas.txt"]:
    rel = os.path.normpath(rel)
    os.makedirs(os.path.dirname(os.path.join(LIB, rel)), exist_ok=True)
    open(os.path.join(LIB, rel), "wb").close()
server._user_folders = lambda: {LIB: "LIB"}


async def main():
    assert "mezclar" in [p.name for p in await server.mcp.list_prompts()]
    assert "ableton_meters" in server.MEZCLA and server.MEZCLA in server.mcp.instructions
    st = await server.ableton_status()
    assert st["tempo"] == 126.0 and st["bar"] == 2.0
    assert st["script"] and "aviso" not in st, st  # Live (falso) cargo el mismo script que el repo
    real_script, rs.SCRIPT = rs.SCRIPT, "viejo"
    assert "reinicia Live" in (await server.ableton_status())["aviso"]
    rs.SCRIPT = real_script
    # marcadores: set_or_delete_cue crea uno en el cabezal; se renombra si ya existe y el cabezal vuelve
    song.cue_points = []
    song.set_or_delete_cue = lambda: song.cue_points.append(Obj(time=song.current_song_time, name=""))
    locs = await server.ableton_locators(add=[{"name": "Drop 1", "bar": 49}, {"name": "Intro", "bar": 1}])
    assert locs == [{"name": "Intro", "bar": 1.0}, {"name": "Drop 1", "bar": 49.0}], locs
    assert (await server.ableton_locators(add=[{"name": "Drop", "bar": 49}]))[1] == {"name": "Drop", "bar": 49.0}
    assert len(song.cue_points) == 2 and song.current_song_time == 4.0
    song.set_or_delete_cue = lambda: song.cue_points.remove(
        next(c for c in song.cue_points if c.time == song.current_song_time))
    pre = await server.ableton_locators(remove=[1, 30])  # sin confirm no borra: dice cual borraria
    assert pre["marcadores"] == [{"name": "Intro", "bar": 1.0}] and len(song.cue_points) == 2, pre
    assert await server.ableton_locators(remove=[1, 30], confirm=True) == [{"name": "Drop", "bar": 49.0}]
    assert (await server.ableton_set_mixer(track=1, volume_db=-3))["volume"] == "-3.0 dB"
    tracks = await server.ableton_list_tracks()
    assert [t["name"] for t in tracks] == ["Kick", "Bass", "Main"] and tracks[1]["volume"] == "-3.0 dB"
    assert (await server.ableton_meters(seconds=0.1))["0"] == 0.7
    try:
        await server.ableton_device_params(track=0, device="Pro-Q")
        raise SystemExit("deberia fallar: no hay dispositivos")
    except Exception as e:
        assert "No hay dispositivo" in str(e), e
    song.tracks[1].devices = [Obj(name="Pro-Q 4", class_name="PluginDevice",
                                  parameters=[Param("Band 1 Used", str), Param("Band 2 Used", str), Param("Output Level", str)])]
    got = await server.ableton_device_params(track=1, device="Pro-Q", match="band 1")
    assert [x["name"] for x in got["params"]] == ["Band 1 Used"] and got["total"] == 1, got
    # paginacion: los cientos de parametros de ZL se leen de 50 en 50
    zl = Obj(name="ZL Equalizer 2", class_name="PluginDevice",
             parameters=[Param(n + str(b), lambda v: "%.2f" % v) for b in range(24)
                         for n in ("Filter Status", "Dynamic ON", "Knee Width", "Freq")])
    song.tracks[1].devices = [zl]
    pg = await server.ableton_device_params(track=1, device=0)
    assert (pg["total"], len(pg["params"]), pg["siguiente"]) == (96, 50, 50), pg
    last = await server.ableton_device_params(track=1, device=0, offset=50, limit=500)  # limite: 100 por llamada
    assert len(last["params"]) == 46 and "siguiente" not in last, last
    # 'On' es ambiguo en ZL (Dynamic ON0...): error con candidatos en vez de mover el primero
    try:
        await server.ableton_set_device_param(track=1, device=0, param="On", value=1)
        raise SystemExit("deberia fallar por ambiguo")
    except Exception as e:
        assert "Dynamic ON0" in str(e) and "varios" in str(e), e
    # escritura por tandas: 120 cambios en 3 tandas; si una falla, no se envia el resto
    ok = [{"param": "Knee Width%d" % (i % 24), "value": 0.5} for i in range(120)]
    assert (await server.ableton_set_device_param(track=1, device=0, changes=ok))["aplicados"] == 120
    sent = []
    real_call = server.call_live
    async def spy(type_, **k):
        sent.append(len(k.get("changes", [])))
        return await real_call(type_, **k)
    server.call_live = spy
    try:
        await server.ableton_set_device_param(track=1, device=0, changes=ok[:60] + [{"param": "Nada", "value": 0}] + ok)
        raise SystemExit("deberia fallar en la segunda tanda")
    except Exception as e:
        assert "cambio 50" in str(e) and "ya aplicadas: 50" in str(e), e
    finally:
        server.call_live = real_call
    assert sent == [50, 50], sent
    song.tracks[1].devices = []
    # onboarding: perfil vacio -> pide datos; plugins que cierran Live no se ofrecen
    prof = await server.ableton_get_profile()
    assert not prof["configurado"] and prof["falta"] == ["nombre", "generos", "bpm", "artistas", "referencias"]
    assert prof["samples"]["total"] == 4 and prof["samples"]["por_tipo"]["vocal"] == 1, prof["samples"]
    assert [os.path.basename(x["ruta"]) for x in await server.ableton_find_samples(tipo="kick")] == ["Kick 01.wav"]
    assert (await server.ableton_find_samples(tipo="hat_open"))[0]["libreria"] == "Pack"
    b = await server.ableton_find_samples(tipo="bass", loops=True, bpm=126)
    assert (b[0]["bpm"], b[0]["key"]) == (125, "Fm") and not await server.ableton_find_samples(tipo="bass", bpm=126)
    assert prof["plugins_listos"] == {"EQ": ["Pro-Q 4"]} and prof["no_usar"][0]["plugin"] == "Ozone 11 Imager"
    await server.ableton_set_profile(nombre="Alan", generos=["techno"], bpm="130-134", artistas=["A", "B", "C"])
    ref = os.path.join(TMP, "ref.wav")
    open(ref, "wb").close()
    await server.ableton_add_reference(ref, nota="graves")
    await server.ableton_add_reference(ref, nota="graves y voz")  # misma ruta: se reemplaza, no se duplica
    for bad in (os.path.join(TMP, "no.wav"), os.path.join(TMP, "plugins.json")):
        try:
            await server.ableton_add_reference(bad); raise SystemExit("deberia rechazar %s" % bad)
        except Exception as e:
            assert "No " in str(e), e
    prof = await server.ableton_get_profile()
    assert prof["configurado"] and prof["perfil"]["referencias"] == [{"ruta": ref, "nota": "graves y voz"}]
    # enlace: se mide una vez (stream) y compare_reference usa la medicion guardada, no la URL caducada
    m = {"lufs": -8.0}
    server._measure_url = lambda u: ("Tema", m)
    await server.ableton_add_reference("https://youtu.be/x", nota="bombo")
    r = (await server.ableton_get_profile())["perfil"]["referencias"][-1]
    assert r == {"ruta": "https://youtu.be/x", "nota": "bombo", "titulo": "Tema", "medicion": m}, r
    # proyectos: sin nombre de set falla; el mismo proyecto se reemplaza y el ultimo queda al final
    server._set_name = lambda: None
    try:
        await server.ableton_save_project("x"); raise SystemExit("deberia pedir nombre")
    except Exception as e:
        assert "Ctrl+S" in str(e), e
    server._set_name = lambda: "Tema UKG"
    await server.ableton_save_project("bombo y bajo", pendiente="voces")
    await server.ableton_save_project("bombo, bajo y voces", nombre="Otro")
    await server.ableton_save_project("drop listo", pendiente="master")
    prof = await server.ableton_get_profile()
    assert [x["nombre"] for x in prof["perfil"]["proyectos"]] == ["Otro", "Tema UKG"] and prof["set_abierto"] == "Tema UKG"
    assert prof["perfil"]["proyectos"][-1]["pendiente"] == "master"
    # grupo: la pista de grupo sale como kind 'group' y sus pistas dicen a que grupo pertenecen
    g = Obj(name="grove"); song.tracks[0].group_track = song.tracks[1].group_track = g
    names = {t["name"]: t for t in await server.ableton_list_tracks()}
    assert names[song.tracks[0].name]["group"] == "grove" and "group" not in names["Main"]
    song.tracks[0].group_track = song.tracks[1].group_track = None
    # produccion: tempo/tonalidad, clip en un hueco que aun no existe (crea escena), notas, no pisar clips
    s = await server.ableton_set_song(tempo=126, key="f#", scale="Minor")
    assert (s["tempo"], s["key"], s["scale_name"]) == (126.0, "F#", "Minor")
    c = await server.ableton_create_clip(track=0, slot=2, bars=1, name="Kick 4x4")
    assert c["length"] == 4.0 and len(song.tracks[1].clip_slots) == 3
    kick = [{"pitch": 36, "start": b, "duration": 0.25, "velocity": 127} for b in range(4)]
    assert (await server.ableton_add_notes(track=0, slot=2, notes=kick))["total"] == 4
    assert (await server.ableton_add_notes(track=0, slot=2, notes=kick[:1], clear=True))["notas_que_se_borran"] == 4
    assert (await server.ableton_add_notes(track=0, slot=2, notes=kick[:1], clear=True, confirm=True))["total"] == 1
    assert (await server.ableton_get_notes(track=0, slot=2))["notes"][0]["pitch"] == 36
    for bad in (lambda: server.ableton_create_clip(track=0, slot=2), lambda: server.ableton_set_song(key="H"),
                lambda: server.ableton_add_notes(track=0, slot=2, notes=[{"pitch": 200, "start": 0}])):
        try:
            await bad(); raise SystemExit("deberia fallar")
        except Exception as e:
            assert "deberia" not in str(e), e
    assert (await server.ableton_clip_props(track=0, slot=2, bars=2))["loop"] == [0.0, 8.0]
    assert "sin_confirmar" in await server.ableton_delete_clip(track=0, slot=2)
    await server.ableton_delete_clip(track=0, slot=2, confirm=True)
    a = await server.ableton_arrange_clip(track=0, bar=1, bars=8, notes=kick + [{"pitch": 36, "start": 20}], name="Intro")
    assert (a["start"], a["end"], a["total"]) == (0.0, 32.0, 5)
    await server.ableton_arrange_clip(track=0, bar=9, bars=8, notes=kick)
    pre = await server.ableton_arrange_clip(track=0, bar=5, bars=2, notes=kick)  # pisa el primero: pide confirm
    assert [c["name"] for c in pre["clips"]] == ["Intro"], pre
    await server.ableton_arrange_clip(track=0, bar=5, bars=2, notes=kick, confirm=True)
    assert [c["start"] for c in await server.ableton_arrange_list(track=0)] == [32.0, 16.0]
    # automatizacion grabada en tiempo real: los ticks (delay > 0) se ejecutan a mano avanzando el tiempo
    queued, rec = [], []
    surface.schedule_message = lambda d, fn: fn() if d == 0 else queued.append(fn)
    song.current_song_time, song.record_mode, song.back_to_arranger = 100.0, False, True  # cabezal pasado el final
    song.session_automation_record = False
    song.re_enable_automation = lambda: None
    song.tracks[0].mixer_device.volume.automation_state = 0
    song.stop_all_clips = lambda: None
    song.is_playing = False
    play = lambda: setattr(song, "is_playing", True)
    song.continue_playing = lambda: queued.append(lambda: queued.append(play))  # arranca despues del salto
    song.stop_playing = lambda: setattr(song, "is_playing", False)
    for t in song.tracks:
        t.can_be_armed, t.arm = True, t is song.tracks[1]
    vol = song.tracks[0].mixer_device.volume
    au = await server.ableton_arrange_automation(track=0, device="mixer", param="volume",
                                                 points=[{"bar": 3, "value": 0.0}, {"bar": 4, "value": 0.8}])
    assert au["recording_seconds"] == round(8 * 60 / 126, 1) and not song.tracks[1].arm, au
    queued.reverse()  # el salto al preroll llega tarde (asincrono): el primer tick ve todavia la posicion vieja
    while queued:
        queued.pop(0)()
        rec.append((song.current_song_time, song.record_mode, round(vol.value, 3)))
        song.current_song_time += 0.5
    assert not any(r for t, r, _ in rec if t < 8) and (10.0, True, 0.4) in rec, rec  # preroll sin grabar, rampa a mitad
    assert not song.record_mode and vol.value == 0.8 and song.tracks[1].arm and surface._rec is None
    assert not song.is_playing  # al acabar la grabacion el transporte se para solo
    # grabar el master por Resampling en una pista nueva; al acabar se desarma y se para
    def new_audio(i):
        t = track("x"); t.can_be_armed, t.arm = True, False
        t.available_input_routing_types = [Obj(display_name="Ext. In"), Obj(display_name="Resampling")]
        song.tracks.append(t)
    song.create_audio_track, song.stop_playing = new_audio, lambda: setattr(song, "is_playing", False)
    song.current_song_time, song.is_playing = 100.0, False
    rm = await server.ableton_record_master(from_bar=3, bars=1)
    mt = song.tracks[rm["index"]]
    assert (rm["track"], mt.input_routing_type.display_name, mt.arm, song.tracks[1].arm) == \
        ("Master Rec", "Resampling", True, False), rm
    queued.reverse()
    seen = []
    while queued:
        queued.pop(0)()
        assert not song.loop or not queued, 'loop activo durante la grabacion'
        seen.append((song.current_song_time, song.record_mode))
        song.current_song_time += 0.5
    assert not any(r for t, r in seen if t < 8) and (10.0, True) in seen, seen
    assert not song.record_mode and not mt.arm and song.tracks[1].arm and not song.is_playing and surface._rec is None and song.loop and mt.mute
    # desde el compas 1 no hay preroll: el primer tick ya ve el cabezal pasado de 0 y aun asi debe grabar y parar
    song.current_song_time = 100.0
    await server.ableton_record_master(from_bar=1, bars=1)
    queued.reverse()
    seen = []
    while queued:
        queued.pop(0)()
        seen.append((song.current_song_time, song.record_mode))
        song.current_song_time += 0.5
    assert any(r for _, r in seen) and len(seen) < 50 and surface._rec is None, seen  # graba y para sin el limite de ticks
    song.tracks.pop()
    surface.schedule_message = lambda d, fn: fn()
    assert await server._song_end() == 64.0  # clip de los compases 9-17 en la pista 0
    song.tracks[0].mute = True
    assert await server._song_end() == 0.0  # pistas en mute (referencia) no cuentan
    song.tracks[0].mute = False
    assert len((await server.ableton_arrange_clear(track=0, from_bar=9))["clips"]) == 1
    assert (await server.ableton_arrange_clear(track=0, from_bar=9, confirm=True))["deleted"] == 1
    assert (await server.ableton_arrange_clear(track=0, confirm=True))["deleted"] == 1
    assert not song.tracks[0].clip_slots[2].has_clip

asyncio.run(main())


async def scan_plugins():
    """ableton_scan_plugins con un Live falso: prueba lo pendiente, borra su pista y apunta el plugin que cierra Live."""
    with open(os.path.join(TMP, "plugins.json"), "w") as f:
        json.dump([{"name": n, "sub": "Fx|EQ", "status": "ok"} for n in ("Pro-Q 4", "Nuevo", "Peta 9 A", "Peta 9 B")], f)
    with open(os.path.join(TMP, "rack_tests.json"), "w") as f:
        json.dump({"Pro-Q 4": {"status": "ok"}}, f)
    tracks, param = [], {"value": 0.0}

    async def fake(type_, **k):
        if type_ == "create_track":
            tracks.append({"name": k["name"], "devices": []})
            return {"index": len(tracks) - 1}
        if type_ == "load_device":
            if k["name"] == "Peta 9 A":
                raise server.ToolError("Ableton cerro la conexion sin responder.")
            tracks[k["track"]]["devices"] = [k["name"]]
            return {}
        if type_ == "list_tracks":
            return tracks
        if type_ == "device_params":
            ps = [{"index": 0, "name": "Device On", "value": 1, "min": 0, "max": 1, "display": "On", "quantized": True},
                  {"index": 1, "name": "Gain", "value": param["value"], "min": 0, "max": 1,
                   "display": "%.2f" % param["value"], "quantized": False}]
            o = k.get("offset", 0)
            return {"device": "Nuevo", "class": "PluginDevice", "total": 2, "params": ps[o:o + k.get("limit", 50)]}
        if type_ == "set_device_param":
            param["value"] = k["value"]
            return {}
        if type_ == "delete_track":
            tracks.pop(k["track"])
            return {}
        raise AssertionError(type_)
    real, server.call_live = server.call_live, fake
    try:
        assert (await server.ableton_get_profile())["plugins_pendientes"]
        try:
            await server.ableton_scan_plugins()
            raise AssertionError("tenia que avisar que Live se cerro")
        except server.ToolError as e:
            assert "Peta 9 A" in str(e)
        t = json.load(open(os.path.join(TMP, "rack_tests.json")))
        assert t["Nuevo"]["status"] == "ok" and t["Nuevo"]["param"] == "Gain" and t["Peta 9 A"]["status"] == "cierra Live", t
        inv = await server.ableton_scan_plugins()  # segunda vuelta: no repite nada
        assert inv["plugins_listos"] == {"EQ": ["Pro-Q 4", "Nuevo"]}, inv
        assert inv["no_usar"] == [{"plugin": "Peta 9 A", "estado": "cierra Live"},
                                  {"plugin": "Peta 9 B", "estado": "cierra Live (misma familia)"}], inv
        assert not (await server.ableton_get_profile())["plugins_pendientes"]
        assert "sin_confirmar" in await server.ableton_scan_plugins(reescanear=True)  # no toca nada sin confirm
    finally:
        server.call_live = real


asyncio.run(scan_plugins())
surface.disconnect()

# generador de presets: plugin dentro del Rack, con estado, parametros elegidos e Ids unicos
import preset_gen  # noqa: E402

fake = {"name": "Fake EQ", "cid": "00000000-0000-0000-0000-000000000001", "cid_hex": "00" * 15 + "01",
        "processor_state": "AB" * 100, "controller_state": "",
        "params": [{"id": i, "name": "Band 1 Gain" if i else "Bypass", "flags": 1, "default": 0.0, "min": -30.0,
                    "max": 30.0} for i in range(3)]}
rack = preset_gen.build_rack(fake)
v = rack.find(".//AudioEffectBranchPreset/DevicePresets/Vst3Preset")
ps = v.find("ParameterSettings")
assert [e.find("ParameterId").get("Value") for e in ps] == ["0", "1", "2"]
assert [e.get("Id") for e in ps] == ["0", "1", "2"]
assert v.find("ProcessorState").text.replace("\n", "") == "AB" * 100 and v.find("ControllerState").text is None
assert v.find("Uid/Fields.3").get("Value") == "1"
# instrumentos (Serum): mismo plugin dentro de un Instrument Rack, sin otros dispositivos de la plantilla
irack = preset_gen.build_rack(dict(fake, name="Fake Synth", sub="Instrument|Synth"))
iv = irack.findall(".//InstrumentBranchPreset/DevicePresets/*")
assert [e.tag for e in iv] == ["Vst3Preset"] and len(iv[0].find("ParameterSettings")) == 3
assert irack.find(".//InstrumentGroupDevice/UserName").get("Value") == "Fake Synth"
# automatizacion escrita en el .als
import alsauto  # noqa: E402
alsauto._selftest()
# EQ dinamicos con cientos de parametros: el Rack (128) lleva bandas enteras con lo dinamico y el On real de ZL
def _p(names): return [{"id": i, "name": n, "flags": 1} for i, n in enumerate(names)]
proq = ["Output Level"] + ["Band %d %s" % (b, x) for b in range(1, 25) for x in (
    "Used", "Enabled", "Frequency", "Gain", "Q", "Shape", "Slope", "Stereo Placement", "Speakers", "Dynamic Range",
    "Dynamics Enabled", "Dynamics Auto", "Threshold", "Attack", "Release", "External Side Chain",
    "Side Chain Low Frequency", "Side Chain High Frequency", "Solo")]
got = [p["name"] for p in preset_gen.pick_params(_p(proq))]
assert {"Band 8 Threshold", "Band 8 Attack", "Band 8 Release", "Band 8 Dynamic Range"} <= set(got), got
assert not [n for n in got if "Side Chain Low" in n or "Solo" in n], got
zl = ["Bypass", "Output Gain"] + ["%s%d" % (x, b) for b in range(24) for x in (
    "Filter Status", "Filter Type", "Order", "LRMode", "Freq", "Gain", "Target Gain", "Q", "Dynamic ON",
    "Dynamic Learn", "Dynamic Bypass", "Threshold (dB)", "Knee Width", "Attack", "Release", "Side Freq", "Side Q")]
got = [p["name"] for p in preset_gen.pick_params(_p(zl))]
assert {"Filter Status3", "Dynamic ON3", "Knee Width3", "Threshold (dB)3", "Release3"} <= set(got), got
assert "Side Freq0" not in got and len(got) == 128
# con el Pro-Q 4 real, el Uid debe salir igual que el que escribio Live
assert preset_gen.uid_fields("72bd57ed605c7e46a64dd2f400758b6f") == [-313016974, 1549813374, -1504849164, 7703407]
# medicion: lectura del log de ffmpeg y comparacion con referencia
import analysis  # noqa: E402
log = "".join("[astats@%s @ 0000] Overall\n[astats@%s @ 0000] RMS level dB: %s\n" % (n, n, v) for n, v in
              [("full", -10), ("mid", -10), ("side", -20), ("sub", -18), ("bajo", -16), ("medios_bajos", -22),
               ("medios", -23), ("presencia", -25), ("aire", -27)])
log += ("[Parsed_ebur128_2 @ 0] Summary:\n  Integrated loudness:\n    I:   -8.6 LUFS\n  Loudness range:\n"
        "    LRA:   6.0 LU\n  True peak:\n    Peak:   0.7 dBFS\n")
m = analysis.parse(log)
assert (m["lufs"], m["lra"], m["true_peak_dbtp"], m["plr"]) == (-8.6, 6.0, 0.7, 9.3)
assert m["bandas_db"]["sub"] == -8 and m["ancho_db"] == -10 and m["correlacion"] == round(0.9 / 1.1, 3)
quiet = dict(m, lufs=-12.6, plr=13.3, bandas_db=dict(m["bandas_db"], sub=-11))
d = analysis.compare(quiet, m)
assert d["lufs"] == -4 and d["bandas_db"]["sub"] == -3 and len(d["notas"]) == 4, d
assert analysis.compare(m, m)["notas"] == ["true peak 0.70 dBTP: riesgo de clipping al convertir a mp3/streaming"]
# User Library desde Library.cfg (instalador y carpeta de presets)
import livepaths  # noqa: E402
livepaths.library_cfg = lambda: ('<UserLibrary>\n\t<LibraryProject Id="4">\n\t\t<ProjectLocation />\n'
                                 '\t\t<ProjectName Value="User Library" />\n\t\t<ProjectPath Value="C:/x/libs" />\n')
assert livepaths.user_library() == os.path.normpath("C:/x/libs/User Library"), livepaths.user_library()
livepaths.library_cfg = lambda: ""
assert livepaths.user_library() is None
# un "Bass" de 5.76 s sin 'loop' en el nombre es un loop; uno de 0.5 s es un golpe
import wave  # noqa: E402
for secs in (5.76, 0.5):
    p = os.path.join(tempfile.mkdtemp(), "Bass_003_C.wav")
    with wave.open(p, "wb") as w:
        w.setnchannels(2), w.setsampwidth(3), w.setframerate(44100), w.writeframes(b"\0" * 6 * int(44100 * secs))
    assert abs(server._wav_seconds(p) - secs) < 0.01
    assert server._is_loop({"ruta": p, "tipo": "bass", "loop": False}) == (secs > 3)
print("OK: todas las pruebas pasaron")
