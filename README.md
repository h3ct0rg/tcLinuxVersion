# Linux Total Commander

Gestor de archivos de doble panel para Linux inspirado en Total Commander: dos paneles,
botonera F3–F8, uso centrado en el teclado, menús contextuales y selector de unidades.

## Requisitos

- Python 3.12 y PyQt6 (paquetes de Ubuntu, sin pip):

```bash
sudo apt install python3-pyqt6
# para ejecutar las pruebas:
sudo apt install python3-pytest python3-pytestqt
```

Opcionales (se detectan solos): `gio` (papelera), `xdg-open`, un emulador de terminal
(`x-terminal-emulator`, `gnome-terminal`, `konsole`, `xfce4-terminal`, …).

## Instalación como aplicación (sin sudo)

```bash
./install.sh      # idempotente: se puede repetir
./uninstall.sh    # quita lanzador, entrada de menú e icono (conserva la configuración)
```

`install.sh` crea:

| Elemento | Ruta |
|---|---|
| Comando `linux-total-commander` | `~/.local/bin/linux-total-commander` |
| Entrada del menú de GNOME | `~/.local/share/applications/linux-total-commander.desktop` |
| Icono SVG propio | `~/.local/share/icons/hicolor/scalable/apps/linux-total-commander.svg` |

El lanzador ejecuta el código desde esta carpeta, así que no la muevas después de instalar
(si la mueves, vuelve a ejecutar `./install.sh`).

## Ejecutar sin instalar

```bash
./run.sh                      # o: python3 -m tlc
./run.sh /ruta/izq /ruta/der  # carpetas iniciales opcionales
```

## Uso

- Cada panel tiene selector de unidad (/, Home y puntos de montaje en /media, /mnt,
  /run/media…, con espacio libre/total), botones atrás/adelante/subir/home, barra de ruta
  editable (Enter para ir) y barra de estado con lo marcado.
- Columnas: Nombre, Ext, Tamaño, Fecha, Atrib. Clic en la cabecera ordena (las carpetas van
  siempre primero y `..` arriba). Clic derecho en la cabecera muestra/oculta columnas.
- Copiar (F5) y Mover (F6) van del panel activo al otro; el destino se puede editar en el
  diálogo (si escribes un nombre nuevo con un solo elemento, se copia/renombra con ese nombre).
- Arrastrar y soltar: arrastra los elementos marcados (o el del cursor; nunca `..`) a otro
  panel, a una carpeta de la lista (se resalta como destino) o a Nautilus/escritorio; también
  se pueden soltar archivos desde Nautilus. Siempre copia por defecto (también desde
  Nautilus); para mover, mantén Shift pulsado al soltar o usa F6. Ctrl = copiar.
  Se confirma igual que F5/F6. Soltar en la misma carpeta, o una carpeta sobre sí misma o su
  interior, no hace nada; las URLs no locales se ignoran con aviso en la barra de estado.
- Borrar (F8/Supr) manda a la papelera por defecto. Shift+F8 / Shift+Supr borra
  permanentemente tras una confirmación explícita.
- Si un destino existe se pregunta: Sí / No / Todos / Ninguno / Cancelar.
- Nunca se copia ni mueve una carpeta dentro de sí misma; los enlaces simbólicos se copian
  como enlaces y no se siguen al borrar. Las operaciones largas muestran progreso cancelable.
- Clic derecho sobre archivos: Abrir, Abrir con…, Ver, Editar, Copiar, Mover, Renombrar,
  Borrar, Copiar ruta, Comprimir (zip/tar.gz), Extraer, Propiedades, Abrir terminal aquí.
  Sobre zona vacía: Nueva carpeta, Nuevo archivo, Pegar, Abrir terminal aquí, Refrescar,
  Mostrar ocultos.
- Los paneles se refrescan solos al cambiar el disco. Se recuerdan las rutas de ambos paneles,
  tamaño de ventana, columnas, orden y "mostrar ocultos" (`~/.config/LinuxTotalCommander/tlc.conf`).

## Atajos de teclado

| Tecla | Acción |
|---|---|
| Tab | Cambiar de panel activo |
| Enter / doble clic | Abrir carpeta o archivo (xdg-open) |
| Backspace | Subir un nivel |
| Alt+← / Alt+→ | Historial atrás / adelante |
| Insert / Espacio | Marcar/desmarcar y bajar (Espacio sobre carpeta calcula su tamaño en segundo plano) |
| Alt+Shift+Enter | Calcular tamaño de todas las carpetas del panel |
| Shift+↑/↓, Ctrl+clic | Marcar |
| Ctrl+A / Ctrl+Shift+A | Marcar todo / desmarcar todo |
| `+` / `-` / `*` | Marcar por patrón / desmarcar por patrón / invertir |
| F3 | Ver (visor interno de texto e imágenes) |
| F4 | Editar ($VISUAL / $EDITOR; editores de consola se abren en terminal) |
| Shift+F4 | Nuevo archivo |
| F5 | Copiar |
| F6 / Shift+F6 (F2) | Mover / Renombrar |
| F7 | Nueva carpeta |
| F8 / Supr | Borrar (papelera) |
| Shift+F8 / Shift+Supr | Borrar permanentemente |
| Ctrl+C / Ctrl+X / Ctrl+V | Copiar / cortar / pegar (compatible con Nautilus) |
| Ctrl+Shift+C | Copiar ruta |
| Alt+F5 / Alt+F9 | Comprimir / extraer |
| Alt+Enter | Propiedades |
| F9 | Abrir terminal aquí |
| Ctrl+R / Ctrl+H | Refrescar / mostrar ocultos |
| Ctrl+U / Alt+= | Intercambiar paneles / misma carpeta en el otro panel |
| Ctrl+L | Editar ruta |
| Alt+F1 / Alt+F2 | Unidad del panel izquierdo / derecho |
| F1 | Ayuda de atajos |
| Alt+F4 | Salir |

## Estructura

- `tlc/fileops.py` — operaciones de archivo puras (sin UI), probadas en `tests/`.
- `tlc/workers.py` — hilo de trabajo + diálogo de progreso cancelable.
- `tlc/panel.py`, `tlc/main_window.py`, `tlc/dialogs.py`, `tlc/viewer.py` — interfaz.
- `tlc/drives.py`, `tlc/terminal.py`, `tlc/utils.py` — unidades, terminal, lanzadores.

## Pruebas

```bash
QT_QPA_PLATFORM=offscreen python3 -m pytest -q tests/
```

Las pruebas solo trabajan en directorios temporales (`tmp_path`).
