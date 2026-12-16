# Compilar DC Movie Player / Build DC Movie Player

El ZIP contiene el código del reproductor en `fuentes-dcmp/player` y la versión local del decodificador en `fuentes-dcmp/ext/dc-libavmpeg`.

The ZIP includes player source in `fuentes-dcmp/player` and the local decoder source in `fuentes-dcmp/ext/dc-libavmpeg`.

Activa el entorno de KallistiOS y ejecuta estos comandos desde `fuentes-dcmp/player`. / Activate the KallistiOS environment and run these commands from `fuentes-dcmp/player`.

```sh
make -f ../ext/dc-libavmpeg/libavmpeg.mk OUT="$PWD/lib" AV_STREAM=2
make disc
```

Copia `1ST_READ.BIN` e `IP.BIN` a `tools/dcmp`, junto al ejecutable de Windows. / Copy `1ST_READ.BIN` and `IP.BIN` to `tools/dcmp` next to the Windows application.

El código de dc-libavmpeg parte del commit `52f7bf9e0c7c550c12af77fee928f7e288e02aa4` e incluye las modificaciones locales de `src/av_main.c`, `src/avmpeg.c` y `src/avmpeg.h`. Los avisos de FFmpeg están en `ext/dc-libavmpeg/vendor/ffmpeg`.

The decoder source starts from dc-libavmpeg commit `52f7bf9e0c7c550c12af77fee928f7e288e02aa4` and includes local changes to `src/av_main.c`, `src/avmpeg.c`, and `src/avmpeg.h`. FFmpeg notices are in `ext/dc-libavmpeg/vendor/ffmpeg`.
