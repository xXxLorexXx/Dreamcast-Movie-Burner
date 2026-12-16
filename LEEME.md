# Dreamcast Movie Burner 3

Convierte una película a un formato que la Dreamcast puede reproducir y la graba en
uno o varios CD-R que **arrancan solos y reproducen la película**.

## Novedad de la versión 3: reproductor propio con menú (DC Movie Player)

En «Reproductor» viene elegido **Reproductor propio con menú (recomendado)**. El disco
lleva nuestro reproductor en vez de SFD_Player, y con el mando de la Dreamcast:

| Botón | Qué hace |
|---|---|
| **A** | Muestra / oculta el menú (no se ve durante la película). Con el menú: cruceta ←/→ para elegir y A para pulsar |
| **START** | Pausa / seguir |
| **L / R** | Retroceder / avanzar 10 s (mantenido, sigue saltando) |
| Cruceta ←/→ (sin menú) | Retroceder / avanzar 1 minuto |
| **X** | Ajustes: TV 4:3 o 16:9, *Ajustar sin cortes* / *Ampliar (zoom)* / *Estirar*, margen de seguridad 0–10 %, 60 Hz o 50 Hz (con cable RGB o compuesto; con VGA/HDMI solo hay 60 Hz), volumen, **sincronía del sonido** (si la voz llega tarde: «adelantar»; si llega antes: «retrasar»; de 20 en 20 ms, hasta ±400 ms), información técnica |
| **Y** | Información técnica (fps, fotogramas perdidos, CPU) |
| **B** | Cerrar el menú |
| A+B+X+Y+START | Volver al menú de la consola |

- Menú con botones: inicio, −1 min, −10 s, play/pausa, +10 s, +1 min, stop, ajustes,
  y barra de progreso con el tiempo.
- Con una **VMU** guarda los ajustes y el punto donde pausaste: al volver a meter el
  disco pregunta si quieres continuar.
- Al cambiar a 50 Hz pregunta «¿Se ve bien la imagen?» y si no contestas en 10 s
  vuelve al modo anterior.
- Formato del disco: MPEG-1 (320 de ancho, sin bandas: el reproductor las pone) +
  audio MP2 44,1 kHz estéreo (32 kHz si hay que ahorrar para que quepa en un CD), a
  23,976 o 25 fps, con un índice para los saltos.
- El sonido de cine (5.1) se mezcla a estéreo con los diálogos a nivel completo y se
  normaliza a volumen de tele (-16 LUFS), con menos diferencia entre diálogos y
  explosiones.
- La opción «Imagen» y el margen del programa son solo los valores iniciales; luego
  se cambian en la consola.

Si prefieres el disco clásico, elige **SFD_Player clásico (sin menú)**: todo funciona
como en la versión 2 (el resto de este documento describe ese modo).

## Novedades de la versión 2

- **Meter la película entera en un solo CD, dure lo que dure.** Marca la casilla
  «Meter la película entera en un solo CD». El programa baja lo justo:
  1. Primero el audio: estéreo → mono → 22 kHz → 16 kHz → 11 kHz.
  2. Después el vídeo (menos kbps). Para que **no se vean cuadraditos**, cuando hay
     pocos kbps suaviza la imagen y le quita ruido, y si hacen falta todavía menos,
     repite fotogramas (se ve menos fluida pero limpia).
  3. Al terminar comprueba el tamaño real; si se pasara del CD, lo repite con un
     poco menos de calidad hasta que quepa.

  Orientativo para un CD de 80 min: 1 h → igual que siempre · 2 h → audio mono y
  vídeo ~540 kbps · 4 h → ~270 kbps, suave · 6–8 h → menos fluida · límite ~13 h.
  Con más de ~8 horas en un CD pueden aparecer algunos bloques (es el límite del
  formato de vídeo de la Dreamcast).

- **Vista previa de 3, 5 o 10 minutos.** Elige la duración y desde qué minuto
  (por defecto, la mitad de la película) y pulsa **Crear vista previa**. Convierte
  solo ese trozo con los mismos ajustes que tendrá la película completa y crea una
  carpeta «… - vista previa N min (Dreamcast)» con:
  - un **.mp4 para verlo en el PC** (se abre solo): enseña justo la parte de la
    imagen que se ve en la Dreamcast y el sonido tal como sonará;
  - un **.cdi** para probarlo en Flycast o grabarlo en un CD-R.

## Cómo se usa

1. Haz doble clic en **Dreamcast Movie Burner 3.exe** (o arrastra la película encima).
2. **Elegir película…** → el programa calcula cuántos discos hacen falta.
3. Ajusta si quieres: pista de audio, subtítulos, imagen, nº de discos o
   «un solo CD». Si tienes dudas, haz una **vista previa** antes.
4. Elige qué hacer:
   - **Convertir y grabar en CD-R**: conecta la grabadora (por ejemplo la ASUS
     SDRW-08D2S-U). Primero convierte todos los discos (sin que tengas que estar
     delante) y después te pide un CD-R virgen para cada uno.
   - **Solo crear la carpeta (sin grabar)**: deja todo preparado en una carpeta
     para grabarlo más tarde, usarlo en un emulador o en GDEMU.
5. Mete el disco 1 en la Dreamcast y enciéndela.

> En el primer inicio, acepta la descarga de herramientas. Mantén `tools` junto al .exe. Si mueves el programa,
> mueve la carpeta `Dreamcast Movie Burner 3` entera.

## La carpeta que se crea

```
Película (Dreamcast)/
├── LEEME.txt
├── Disco 1 de 2/
│   ├── Película - Disco 1 de 2.cdi      ← imagen lista para grabar / emulador / GDEMU
│   └── archivos del disco/              ← contenido del CD (opcional)
│       ├── 1ST_READ.BIN                 ← reproductor (DC Movie Player o SFD_Player)
│       ├── IP.BIN                       ← sector de arranque
│       ├── MOVIE.MPG, MOVIE.IDX, DCMP.INI  ← película, índice y ajustes (reproductor propio)
│       └── movie/BUMPER.SFD             ← la película en formato Sofdec (SFD_Player)
└── Disco 2 de 2/ …
```

Si la película cabe en un solo disco no hay subcarpetas «Disco N». Para grabar
más tarde una imagen usa **Grabar un .cdi existente…**.

Modo sin ventana (para usuarios avanzados):
`"Dreamcast Movie Burner 3.exe" --crear-carpeta "película.mkv" "carpeta destino"`
crea la carpeta con los ajustes recomendados y deja un `registro_conversion.txt`.
Añade `--un-cd` al final para meterla entera en un solo CD.

## Opciones recomendadas (ya vienen puestas)

| Opción | Valor | Por qué |
|---|---|---|
| Resolución | 352×240 | Máximo que admite el reproductor de la Dreamcast |
| Vídeo | MPEG-1/Sofdec, 1000–2800 kbps | Más de 2800 puede dar tirones |
| Audio | ADX estéreo 44,1 kHz | Formato nativo |
| Imagen | Bandas negras | Respeta la proporción de las pelis panorámicas |
| Margen para tele | Activado (3 % por lado) | Las teles de tubo recortan los bordes; así no se pierde nada |
| Colores | Rango completo (0–255) | El reproductor de la Dreamcast lo espera así; si no, los negros salen grises |

> El reproductor de la Dreamcast solo enseña los 320 píxeles centrales de los 352
> del vídeo. El programa ya lo tiene en cuenta: coloca la imagen en esa zona
> visible y con la proporción correcta, así que no se recorta ni se deforma.
| CD-R | 80 min / 700 MB, buena marca | Los de 99/100 min suelen fallar |
| Velocidad | Mínima | Discos más fiables en el lector de la Dreamcast |
| Discos | Automático | Película de 2 h → 2 discos de 1 h a ~1070 kbps |

Cada disco empieza 3 segundos antes de donde acabó el anterior, para que no
te pierdas nada al cambiar de disco.

## Compatibilidad de la consola

Los CD-R autoarrancables solo funcionan en consolas que admiten el truco MIL-CD.
Mira el número de revisión en la pegatina de debajo (0, 1 o 2 en un círculo):

- **Rev 0 y Rev 1** → funcionan.
- **Rev 2 (desde octubre de 2000)** → normalmente **no** funcionan.

## Otras funciones

- **Grabar un .cdi existente…**: vuelve a grabar una imagen ya creada (por ejemplo
  para hacer otra copia o si falló un disco).
- **Guardar también la carpeta después de grabar**: conserva las imágenes para
  grabar más copias más tarde.
- Subtítulos: puedes usar los que vienen dentro del MKV o un archivo .srt/.ass
  aparte (si hay un .srt con el mismo nombre que la película se elige solo).
  Se incrustan en la imagen.

## Si algo falla

- **No aparece la grabadora**: conéctala y pulsa «Buscar». Si sigue sin salir,
  haz clic derecho sobre el .exe → *Ejecutar como administrador*.
- **El disco no arranca en la Dreamcast**: prueba otra marca de CD-R, graba a
  velocidad mínima y limpia el disco del centro hacia fuera.
- El .exe no necesita Python. Los archivos `.pyw`/`.py` son el código fuente
  (solo hacen falta si quieres modificar el programa).

## Créditos

El reproductor propio (`tools/dcmp`) está hecho con KallistiOS y la librería
dc-libavmpeg (FFmpeg 0.5: MPEG-1 + MP2); su código está en `fuentes-dcmp/player` dentro del paquete ZIP.

Las herramientas de la carpeta `tools` proceden de
[Video2DreamcastDisc](https://github.com/alex-free/video2dreamcastdisc) 1.1.4 de
Alex Free (dominio público) y sus componentes (FFmpeg, cdrtools, cdi4dc, cdirip,
SFD_Player…); sus licencias están en `tools/licenses`.
