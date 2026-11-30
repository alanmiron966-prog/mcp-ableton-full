# MCP Ableton Full

Produce, mezcla y masteriza canciones completas en Ableton Live 12 hablando con Claude.

Controla Ableton Live 12 desde Claude: componer (pistas, clips, notas, samples), arreglar en el Arrangement
(clips y automatizacion), mezclar (mixer, plugins con valores reales como "250 Hz" o "-3 dB") y medir el
master (LUFS, true peak, balance por bandas) comparado con tus temas de referencia. Todo local: Live escucha
solo en 127.0.0.1:9877.

## Requisitos

- Windows o macOS, Ableton Live 12
- [uv](https://docs.astral.sh/uv/) (instala Python 3.14 y las dependencias solo)
- ffmpeg en el PATH (para medir audio)
- Claude Code

## Instalacion

1. Cierra Live.
2. `python install.py` copia el Remote Script a tu User Library y registra el servidor `ableton` en Claude Code.
3. Abre Live > Preferencias > Link, Tempo & MIDI > Control Surface: **AbletonClaude**.
4. En Claude Code, `/mcp` debe mostrar `ableton` conectado.

### Instalacion en Mac, paso a paso

1. Instala las herramientas desde Terminal: `brew install uv ffmpeg git` (sin Homebrew:
   [brew.sh](https://brew.sh)) y Claude Code.
2. Abre Live una vez y cierralo: asi crea sus preferencias en `~/Library/Preferences/Ableton`, de donde
   `install.py` saca la User Library.
3. `git clone https://github.com/alanmiron966-prog/mcp-ableton-full.git && cd mcp-ableton-full`
4. `python3 install.py`: copia el Remote Script a `<User Library>/Remote Scripts/AbletonClaude` y registra el
   servidor en Claude Code.
5. Abre Live > Settings > Link, Tempo & MIDI > Control Surface: **AbletonClaude**.
6. La primera vez que Claude lea el nombre del set o lo recargue (`ableton_reload_set`), macOS pide permiso de
   Accesibilidad y Automatizacion para la terminal (Ajustes del Sistema > Privacidad y seguridad): aceptalo.
7. Los plugins se buscan en `/Library/Audio/Plug-Ins/VST3` y `~/Library/Audio/Plug-Ins/VST3` (los AU no).

## Acciones que borran o sobrescriben

Borrar pistas, dispositivos, clips o marcadores, dibujar encima de clips, reemplazar notas, reescanear los
plugins y guardar/cerrar/reabrir el set (`ableton_reload_set`) piden `confirm=true`. Sin el, la herramienta no
toca nada y devuelve lo que haria, para que Claude te lo ensene antes.

Los plugins con cientos de parametros (ZL Equalizer tiene 611) se leen por paginas (`offset`, `limit`, max 100)
y se escriben en tandas de 50 (`changes`); si una tanda falla, no se envia el resto.

## Primer uso

1. **Plugins** (`ableton_scan_plugins`, unos minutos con un set vacio abierto): escanea tus VST3, genera un
   Rack por plugin con sus parametros expuestos y prueba cada uno en Live. Los que funcionan salen en
   `plugins_listos`; los que cierran Live quedan en `no_usar` (si Live se cierra, abrelo y Claude sigue donde iba).
2. **Perfil**: Claude te pregunta nombre, generos y 1-3 temas de referencia (archivos de audio).

## Que hace

- Pedir una cancion entrega el proyecto completo: produccion en el Arrangement (un sonido por pista, secciones
  marcadas con `ableton_locators`), mezcla y master en el mismo set, medido contra tus referencias.
  Guarda el set con nombre (Ctrl+S, Cmd+S en Mac) antes de empezar: medir el master lo necesita.
- **Mezcla en una orden**: escribe "mezcla mi track" (o usa el prompt `/mezclar`) y Claude ajusta niveles,
  EQ, bombeo con el kick, reverb/delay y paneo, y lo comprueba midiendo el master contra tu referencia.
- Samples: escanea tus librerias y las busca por tipo (kick, clap, hat_closed...).
- Si actualizas el Remote Script y no reinicias Live, `ableton_status` lo avisa.

## Medir el master sin exportar

`ableton_record_master` graba la salida del master en la pista "Master Rec". Live bloquea el wav recien
grabado hasta cerrar el set, asi que `ableton_reload_set` guarda, cierra y reabre Live (unos 35 s) y devuelve
la toma para `ableton_analyze_audio` o `ableton_compare_reference`.

## Limites conocidos

- Tras actualizar el Remote Script hay que reiniciar Live: cambiar el Control Surface no recarga el codigo.
- La automatizacion del Arrangement se graba en tiempo real (la API de Live no deja escribirla directa).
- Ozone cuelga Live al cargarlo desde el MCP.

## Pruebas

`uv run --directory server python ../tests/test_sin_ableton.py` (no necesita Live).

## Licencia

MIT. Las ideas de marcadores y aviso de version vienen de
[ahujasid/ableton-mcp](https://github.com/ahujasid/ableton-mcp) (MIT).
