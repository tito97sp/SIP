# SIP Riego

Controlador de riego para Raspberry Pi pensado para **fincas sin internet**. Se maneja desde el
navegador o desde la app móvil **SIP Riego**, por el Wi-Fi propio de la Pi o por **Bluetooth**, sin que
ni la Pi ni el teléfono necesiten conexión a internet.

Es un fork de [SIP (Sustainable Irrigation Platform)](https://github.com/Dan-in-CA/SIP) con estos
añadidos:

- **App móvil** ([SIP-movile-app](https://github.com/tito97sp/SIP-movile-app)): estado, riego manual,
  programas, ejecución única, registro, opciones y estaciones. Se empareja con el QR de la etiqueta
  de la caja.
- **Plugin `mobile_bridge`**: pasarela Bluetooth LE con PIN, hotspot Wi-Fi, etiqueta QR, y
  exportación e importación de la configuración completa en JSON.
- **Python 3.11 a 3.14** (Raspberry Pi OS Bookworm y Trixie), sin dependencias extra.
- **`--port`** y reinicio sin systemd: se puede ejecutar a mano, con cron o en un PC/WSL para pruebas.

```
 Teléfono (app SIP Riego)                  Raspberry Pi
 ┌──────────────────────┐   Wi-Fi hotspot   ┌──────────────────────────────┐
 │ Wi-Fi  ── HTTP ──────┼──────────────────▶│ SIP (web + API, puerto 80)   │──▶ relés / GPIO
 │ Bluetooth ── BLE ────┼──────────────────▶│ mobile_bridge ─▶ HTTP local  │
 └──────────────────────┘   PIN de 6 cifras └──────────────────────────────┘
```

## Hardware

| Placa | Funciona | Notas |
|-------|----------|-------|
| Pi 3 / 4 / 5 | Sí | Referencia. |
| Pi Zero 2 W | Sí | Opción económica recomendada: Wi-Fi y Bluetooth integrados. |
| Pi Zero W / WH | Sí, más lenta | Arranque de ~30 s; usar Raspberry Pi OS Lite de 32 bits. |
| Pi Zero (sin W) | No | Sin Wi-Fi ni Bluetooth. |
| Pico / Pico W | No | Microcontrolador sin Linux: no puede ejecutar SIP. |

SIP usa unos 45 MB de RAM; el Bluetooth añade unos 20 MB. Las estaciones se conectan con una placa
de relés a los GPIO, una placa OpenSprinkler o un registro de desplazamiento (ver la
[wiki de SIP](https://github.com/Dan-in-CA/SIP/wiki)). Fuente recomendada: 5 V / 2,5 A.

## Instalación en la Raspberry Pi

```bash
sudo apt install -y git python3
cd /home/pi
git clone https://github.com/tito97sp/SIP.git
cd SIP

sudo tools/mobile_bridge/setup.sh all     # Bluetooth + hotspot Wi-Fi + activa el plugin
./sip_service.sh                          # instala SIP como servicio de systemd
sudo systemctl start sip.service
```

- `setup.sh ble` instala solo el Bluetooth; `setup.sh hotspot [SSID] [CLAVE]` crea solo el hotspot
  (IP 10.42.0.1). Con el hotspot, `wlan0` deja de conectarse a otras redes: usa Ethernet para el
  mantenimiento con internet.
- Para los relés hace falta una librería GPIO: `sudo apt install python3-rpi.gpio`, o `python3-rpi-lgpio`
  en la Pi 5.
- Actualizar: `git pull` y reiniciar SIP, o con el plugin *System Update*.

Después, en la web de SIP (`http://<ip-de-la-pi>`): *Plugins › Mobile App Bridge*. Comprueba que el
Bluetooth aparece como **advertising**, imprime la etiqueta QR y pégala dentro de la caja del
controlador.

## La app móvil

1. Instala el APK de la última [release](https://github.com/tito97sp/SIP-movile-app/releases).
   Las siguientes versiones se instalan desde la propia app.
2. *Añadir controlador › Escanear etiqueta QR*.
3. Pulsa **Wi-Fi** o **Bluetooth** en la tarjeta del controlador.

La app tiene un **modo demo** con un SIP simulado para probarla sin hardware.

## Ejecutar sin servicio, o en un PC / WSL

```bash
sudo python3 -u sip.py            # a mano, puerto guardado en Options (80 por defecto)
python3 -u sip.py --port 8080     # otro puerto para esta ejecución (sin sudo por encima de 1024)
python3 -u sip.py --host 0.0.0.0  # escuchar en todas las IPv4 (127.0.0.1 = solo este equipo)
python3 sip.py --help
```

- Sin librería GPIO (PC, WSL) SIP funciona igual pero no activa relés: útil para probar.
- En WSL, si el navegador de Windows no llega a SIP, usa `--host 0.0.0.0` y abre `http://<IP de WSL>:8080`
  (`hostname -I` en WSL), reenvía el puerto desde la pestaña *Ports* de VS Code, o activa
  `networkingMode=mirrored` en `.wslconfig`.
- `--port` y `--host` solo valen para esa ejecución; si guardas *Options* en la web, quedan guardados.
- Arranque automático sin systemd: `sudo crontab -e` y
  `@reboot sleep 20 && cd /home/pi/SIP && python3 -u sip.py >> sip.log 2>&1`.
- Fuera de systemd, *Restart* y los cambios de puerto reinician el proceso con los mismos argumentos.

## API

| Ruta | Uso |
|------|-----|
| `/jc`, `/js`, `/jo`, `/jn`, `/jp`, `/jl` | Estado, estaciones, opciones, nombres, programas y registro en JSON (plugin `mobile_app`) |
| `/cv`, `/sn`, `/cr`, `/cp`, `/dp`, `/rp`, `/cl` | Control: modo, estaciones, ejecución única, programas, registro |
| `GET /api/v1/info` | Identidad y capacidades del controlador (sin contraseña) |
| `GET /api/v1/config` | Exporta opciones, estaciones y programas |
| `POST /api/v1/config` | Importa una configuración completa o parcial (`?dry_run=1` solo valida) |
| `GET /api/v1/changelog` | Cambios de cada versión instalada (`?since=4.1.62` solo los posteriores) |

Si la contraseña de SIP está activada, añade `pw=<contraseña>` a cada petición. El protocolo Bluetooth
y el formato de configuración están documentados en el repositorio de la app (`docs/`).

## Pruebas

```bash
python3 -m unittest discover -s tests                            # plugin y validación de importación
python3 tests/ble_socket_sim.py --sip-port 8080 --listen 9999    # enlace BLE simulado por TCP
```

El simulador permite ejecutar las pruebas de extremo a extremo de la app contra un SIP real sin
Bluetooth (ver `docs/testing.md` en el repositorio de la app).

## Versiones y changelog

Los commits siguen [Conventional Commits](https://www.conventionalcommits.org/es/) y las versiones
[Semantic Versioning](https://semver.org/lang/es/) (`MAJOR.MINOR.PATCH`). Las PR se fusionan con
*squash*, así que su título es el commit que cuenta (la CI lo comprueba):

| Commit | Ejemplo | Nueva versión |
|--------|---------|---------------|
| `feat:` | `feat: avisos de lluvia en el móvil` | minor (4.2.0 → 4.3.0) |
| `fix:`, `perf:` | `fix(ble): reconectar tras reiniciar` | patch (4.2.0 → 4.2.1) |
| `feat!:` o `BREAKING CHANGE:` en el cuerpo | `feat!: nuevo formato de configuración` | major (4.2.0 → 5.0.0) |
| `docs:`, `chore:`, `ci:`, `test:`, `refactor:`, `style:`, `build:` | `docs: instalación` | ninguna |

Al llegar a `master`, la CI (`release.yml`) calcula la versión con `tools/changelog.py`, crea la
release `vX.Y.Z` con el changelog como notas y adjunta el paquete y `changelog.json`. El paquete
lleva también el historial, que la app muestra después de actualizar el controlador.

```bash
python3 tools/changelog.py next                    # próxima versión (vacío si no toca)
python3 tools/changelog.py notes --version 4.2.0   # notas en Markdown
```

## Estructura

| Ruta | Contenido |
|------|-----------|
| `sip.py` | Programa principal y bucle de riego |
| `webpages.py`, `urls.py`, `templates/` | Interfaz web y API |
| `plugins/` | Plugins (`mobile_bridge.py`, `_ble_bridge.py`, `mobile_app.py`…) |
| `tools/mobile_bridge/` | `setup.sh` y documentación de la pasarela |
| `data/` | Configuración y registro de esta instalación (no se versiona) |
| `web/`, `cheroot/`, `blinker/`, `six.py` | Librerías incluidas |

## Créditos y licencia

Basado en [SIP](https://github.com/Dan-in-CA/SIP) de Dan-in-CA y su comunidad, a quienes se deben el
núcleo, los plugins originales y las traducciones de la interfaz.

Licencia GNU GPL, como el proyecto original. Las librerías incluidas mantienen sus licencias (por
ejemplo `web/LICENSE-legacy-cgi.txt`).
