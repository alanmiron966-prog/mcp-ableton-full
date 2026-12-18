"""Automatizacion del Arrangement escrita directo en el .als (la API de Live no deja escribirla).
El parametro se localiza comparando dos guardados: uno con el parametro en un valor testigo y otro sin el."""
import gzip
import math
import xml.etree.ElementTree as ET

TRACK_TAGS = ("MidiTrack", "AudioTrack", "GroupTrack", "ReturnTrack", "MainTrack", "MasterTrack")
FOREVER = -63072000.0  # tiempo del evento inicial que Live pone en cada envolvente


def load(path):
    with gzip.open(path, "rb") as f:
        return ET.ElementTree(ET.fromstring(f.read()))


def save(tree, path):
    data = ET.tostring(tree.getroot(), encoding="utf-8", xml_declaration=True)
    with gzip.open(path, "wb") as f:
        f.write(data)


def _manuals(tree):
    """{id de AutomationTarget: (valor Manual, elemento del parametro, pista)}."""
    out = {}
    for tr in tree.getroot().iter():
        if tr.tag not in TRACK_TAGS:
            continue
        for el in tr.iter():
            at, man = el.find("AutomationTarget"), el.find("Manual")
            if at is not None and man is not None:
                try:
                    out[at.get("Id")] = (float(man.get("Value")), el, tr)
                except (TypeError, ValueError):
                    pass  # Manual no numerico (booleanos 'true'): no se busca por ahi
    return out


def find_target(probe, base):
    """Id del unico parametro cuyo Manual cambio entre el guardado testigo y el normal, con sus dos valores."""
    a, b = _manuals(probe), _manuals(base)
    diff = [i for i in a if i in b and abs(a[i][0] - b[i][0]) > 1e-7]
    if len(diff) != 1:
        raise ValueError("Esperaba 1 parametro cambiado en el .als y hay %d" % len(diff))
    i = diff[0]
    return i, a[i][0], b[i][0]


def db_to_amp(display):
    s = str(display).lower().replace("db", "").strip()
    if "inf" in s:
        return 0.0003162277571  # -70 dB, el minimo del fader
    return 10 ** (float(s) / 20.0)


def xml_values(probe_info, sentinel_xml, orig_xml):
    """Convierte los puntos (valor interno de la API) al valor que guarda el .als.
    Iguales en casi todo; el volumen y los envios del mixer se guardan como amplitud lineal."""
    pts = probe_info["points"]
    if abs(sentinel_xml - probe_info["sentinel"]) < 1e-4 and abs(orig_xml - probe_info["orig"]) < 1e-4:
        return [(p["beat"], p["value"]) for p in pts]
    if probe_info["mixer"] and "db" in probe_info["sentinel_display"].lower():
        if abs(db_to_amp(probe_info["sentinel_display"]) - sentinel_xml) < 0.01 * max(sentinel_xml, 1e-3):
            return [(p["beat"], db_to_amp(p["display"])) for p in pts]
    raise ValueError("No se como guarda el .als el parametro '%s' (API %.4f -> .als %.4f)"
                     % (probe_info["param"], probe_info["sentinel"], sentinel_xml))


def _value_at(events, t, default):
    prev = None
    for tm, v in events:
        if tm > t:
            if prev is None:
                return default
            (t0, v0), (t1, v1) = prev, (tm, v)
            return v0 + (v1 - v0) * (t - t0) / ((t1 - t0) or 1)
        prev = (tm, v)
    return prev[1] if prev else default


def write_envelope(tree, target_id, points):
    """Reemplaza el tramo [primer punto, ultimo punto] de la envolvente del parametro por points [(beat, valor)];
    antes y despues queda lo que habia (o el valor fijo del parametro si no habia automatizacion)."""
    manual, _el, track = _manuals(tree)[target_id]
    envs = track.find("AutomationEnvelopes/Envelopes")
    if envs is None:
        raise ValueError("La pista no tiene AutomationEnvelopes en el .als")
    env = next((e for e in envs.findall("AutomationEnvelope")
                if e.find("EnvelopeTarget/PointeeId").get("Value") == target_id), None)
    if env is None:
        ids = [int(e.get("Id")) for e in envs.findall("AutomationEnvelope")]
        env = ET.SubElement(envs, "AutomationEnvelope", Id=str(max(ids, default=-1) + 1))
        ET.SubElement(ET.SubElement(env, "EnvelopeTarget"), "PointeeId", Value=target_id)
        auto = ET.SubElement(env, "Automation")
        ET.SubElement(auto, "Events")
        ET.SubElement(ET.SubElement(auto, "AutomationTransformViewState"), "IsTransformPending", Value="false")
        ET.SubElement(auto.find("AutomationTransformViewState"), "TimeAndValueTransforms")
    events_el = env.find("Automation/Events")
    # orden estable por tiempo: dos eventos en el mismo beat son un salto y su orden importa
    old = sorted(((float(e.get("Time")), float(e.get("Value"))) for e in events_el.findall("FloatEvent")),
                 key=lambda e: e[0])
    if not old:
        old = [(FOREVER, manual)]
    start, end = points[0][0], points[-1][0]
    before = [e for e in old if e[0] < start]
    after = [e for e in old if e[0] > end]
    new = before + [(start, _value_at(old, start, manual))] + list(points) + \
          [(end, _value_at(old, end, manual))] + after
    for e in list(events_el):
        events_el.remove(e)
    for n, (t, v) in enumerate(new):
        ET.SubElement(events_el, "FloatEvent", Id=str(n + 1), Time=repr(float(t)), Value=repr(float(v)))
    return len(new)


def _selftest():
    xml = ("<Ableton><LiveSet><Tracks><MidiTrack Id='1'><AutomationEnvelopes><Envelopes/></AutomationEnvelopes>"
           "<Volume><Manual Value='1'/><AutomationTarget Id='7'/></Volume></MidiTrack></Tracks></LiveSet></Ableton>")
    t = ET.ElementTree(ET.fromstring(xml))
    p = ET.ElementTree(ET.fromstring(xml.replace("Manual Value='1'", "Manual Value='0.5'")))
    assert find_target(p, t) == ("7", 0.5, 1.0)
    assert write_envelope(t, "7", [(4.0, 0.2), (8.0, 0.8)]) == 5
    ev = [(float(e.get("Time")), float(e.get("Value"))) for e in t.iter("FloatEvent")]
    assert ev == [(FOREVER, 1.0), (4.0, 1.0), (4.0, 0.2), (8.0, 0.8), (8.0, 1.0)], ev
    write_envelope(t, "7", [(5.0, 0.4), (6.0, 0.6)])  # segundo tramo dentro del primero: respeta la rampa vieja
    ev = [(float(e.get("Time")), round(float(e.get("Value")), 3)) for e in t.iter("FloatEvent")]
    assert ev[2:] == [(4.0, 0.2), (5.0, 0.35), (5.0, 0.4), (6.0, 0.6), (6.0, 0.5), (8.0, 0.8), (8.0, 1.0)], ev
    assert abs(db_to_amp("-12.0 dB") - 0.2512) < 1e-3 and math.isclose(db_to_amp("0 dB"), 1.0)
    print("alsauto ok")


if __name__ == "__main__":
    _selftest()
