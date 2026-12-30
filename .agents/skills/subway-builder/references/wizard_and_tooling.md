# Wizard Studio, Map Analyzer y Herramientas CLI

Este documento detalla la suite vigente de herramientas interactivas y utilidades
de consola de Subway Builder Mexico. Para los defaults actuales del motor v2 y
del Wizard, consultar primero [Demanda y Wizard](../../../../docs/demand-wizard.md).

Los comandos suponen un Python con dependencias del proyecto y la raiz del
repositorio como directorio actual. Para WSL y errores de permisos, seguir
[SKILL.md](../SKILL.md). Confirmar flags en `--help` antes de automatizar.

---

## 1. Asistente Visual Integral (Wizard Studio)

El **Wizard Studio** es la aplicacion web local principal construida con la
identidad visual del Metro de la Ciudad de Mexico (disenada por **Lance Wyman**):

```bash
# Lanzamiento directo en consola:
python tools/wizard.py
# O en Windows mediante doble clic:
wizard.bat
```

El servidor web inicia en `http://localhost:8080` (o siguiente puerto libre) e
implementa una experiencia guiada en 6 pasos:

```text
[1. Proyectos & BBOX] ---> [2. Fuentes INEGI/EIC] ---> [3. Demanda v2 / EIC 2025]
         |                           |                            |
         v                           v                            v
[4. POIs y Trafico]   ---> [5. Compilacion SSE]   ---> [6. Visor & ZIP]
```

### Paso 1: Proyectos y Delimitacion Espacial
- **Gestion Aislada:** Permite crear proyectos nuevos o alternar entre ciudades existentes sin fuga de datos (`resetProjectSession()`).
- **Tiradores Interactivos de BBOX:** 4 marcadores arrastrables en las esquinas (`NW, NE, SE, SW`) sincronizados en tiempo real con los campos de coordenadas.
- **Encuadre Cinematografico 16:9:** Marco de captura rapida para calibrar la posicion y zoom inicial de la camara (`initial_center`, `initial_zoom`).
- **Nucleo Urbano LOD (Concave Hull):** Trazado poligonal manual o calculo automatico con **Auto Censo** (`/api/auto-urban-polygon`).
- **Zonas Aisladas (`isolated_zones`):** Delimitacion de islas habitadas sin puente.

### Paso 2: Fuentes de Datos INEGI / EIC / OSM
- Muestra explicitamente la ruta aislada del proyecto (`data/<city_slug>/`).
- Permite preparar y descargar EIC 2025, CPV/Marco 2020, SAIC/CE 2023, DENUE y OSM PBF.
- Reserva la raiz `data/` exclusivamente para fuentes nacionales compartidas.

### Paso 3: Demanda v2 y Referencia EIC 2025
- Configura el motor predeterminado `demand.engine: v2`, manzanas oficiales, ocupados censales y empleo automatico CE/DENUE.
- Vincula la referencia **EIC 2025** (`conjunto_datos_eic2025_105.csv` y `personasXX.csv`). ENOE y CONAPO quedan sin seleccionar para v2.
- Permite ejecutar **Comprobar sensibilidad** (`stage=sensitivity`) antes de compilar.

### Paso 4: POI Studio Integrado y Calibracion Vial
Editor cartografico unificado (el servidor standalone fue retirado; `tools/poi_studio.py` permanece solo como modulo helper interno):
1. **POIs y Editor:** Listado, prefijos (`AIR_`, `UNI_`, `SPO_`, `MED_`, `TOU_`, `TRA_`) y calculo de absorcion DENUE segun `radius_m` y `mode`.
2. **Colonias:** Extraccion toponimica (`places`) y sugerencias automaticas.
3. **Afluencia y Exclusiones:** Trazado de `affluence_zones` y `exclusion_zones`.
4. **Calibracion Vial y Trafico (OSRM):** Slider `routing.driving_speed_multiplier` (`0.25-2.50`, default `1.0`) aplicado post-OSRM sin invalidar cache.

### Paso 5: Compilacion y Terminal de Telemetria en Vivo
- Compilacion completa o solo regeneracion de demanda (`--skip-map`), solo toponimia (`labels_only`) o actualizacion de configuracion.
- Opcion **Solo parques urbanos** (`urban_parks_only`).
- Streaming en vivo via **Server-Sent Events (SSE)** con ejecucion en WSL 2 y empaquetado final.

### Paso 6: Visor de Demanda WebGL y Exportacion
- Inspeccion de densidades residenciales y de empleo, calibracion vial efectiva (`metadata.routing_calibration`) y descarga directa del paquete ZIP (`dist/<ciudad>/<CODIGO>.zip`).

Antes de entregar una descarga, comprobar que pertenece al build actual y a la
configuracion seleccionada. Verificar miembros y referencias segun
[game_engine_specs.md](game_engine_specs.md), y observar importacion, carga,
guardado y recarga antes de afirmar jugabilidad.

---

## 2. Map Analyzer (Visor Independiente)

Para explorar un mapa ya generado sin modificarlo ni ejecutar el compilador:

```bash
python tools/map_analyzer.py
# O en Windows mediante doble clic:
map_analyzer.bat
```

Importa ZIP o `demand_data.json` y muestra mapas de calor, balance territorial,
correlacion por celdas y flujos origen-destino. Consultar [Map Analyzer](../../../../docs/map-analyzer.md).

---

## 3. Compilador de Linea de Comandos (`build.py`)

La herramienta principal para ejecuciones automatizadas o generacion en terminal:

```bash
# Compilacion completa (Cartografia 3D + Demanda v2 + Empaquetado ZIP):
python build.py cities/<ciudad>.yaml

# Solo demanda (requiere PMTiles y roads.geojson compatibles para generar ZIP):
python build.py cities/<ciudad>.yaml --skip-map

# Incluir geometrias drivingPath para auditoria SIG externa:
python build.py cities/<ciudad>.yaml --include-driving-path

# Especificar carpetas de datos o salida personalizadas:
python build.py cities/<ciudad>.yaml --data-dir data/mi_ciudad --output-dir dist/mi_ciudad
```

---

## 4. Utilidades de Soporte Vigentes

- **`tools/stop_wizard.py` / `stop_wizard.bat`:** Detiene limpiamente procesos del Wizard, `build.py` y contenedores OSRM.
- **`tools/patch_depot_wsl.py`:** Parches cartograficos aplicados en WSL 2 sobre `depot.maps`.
- **`tools/check_building_index.py`:** Verificacion del indice de memoria de edificios 3D.
- **`tools/compare_demand_v2.py`:** Comparativa de soporte del motor `demand_v2`.
- **`tools/build_wizard_assets.cjs`:** Compila Tailwind, Leaflet y Lucide desde `tools/wizard-assets/`.

---

## 5. Suite de Pruebas Unitarias

```bash
# Ejecutar la suite completa:
python -m unittest discover -s tests

# Ejecutar pruebas especificas:
python -m unittest tests/test_encoding.py
python -m unittest tests/test_demand_v2.py
python -m unittest tests/test_road_routing.py
```
