#!/usr/bin/env bash
# Compile whisper-cli.exe et gpus.exe (MSYS2 UCRT64 : gcc cmake ninja shaderc vulkan-headers
# vulkan-loader spirv-headers). Usage : compiler.sh <sources whisper.cpp v1.9.6> <app/bin> <coeurs>
set -euo pipefail
SRC=$(cygpath -u "$1"); SORTIE=$(cygpath -u "$2"); J=${3:-8}; ICI=$(cd "$(dirname "$0")" && pwd)
B="$SRC/build-chroniques"; mkdir -p "$B" "$SORTIE"
# MinGW ne connait pas toujours THREAD_POWER_THROTTLING_STATE.
sed -i 's/#if _WIN32_WINNT >= 0x0602$/#if _WIN32_WINNT >= 0x0602 \&\& !defined(__MINGW32__)/' "$SRC/ggml/src/ggml-cpu/ggml-cpu.c"
# Le manifeste met arguments et fichiers en UTF-8 : dossiers et noms accentues acceptes.
cat > "$B/utf8.manifest" <<'M'
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly manifestVersion="1.0" xmlns="urn:schemas-microsoft-com:asm.v1"><application><windowsSettings>
<activeCodePage xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">UTF-8</activeCodePage>
</windowsSettings></application></assembly>
M
echo '1 24 "utf8.manifest"' > "$B/utf8.rc"
(cd "$B" && windres utf8.rc -O coff -o utf8.o)
cmake -S "$SRC" -B "$B" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON \
  -DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON -DGGML_NATIVE=OFF -DGGML_VULKAN=ON \
  -DGGML_OPENMP=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF \
  -DCMAKE_EXE_LINKER_FLAGS="$(cygpath -m "$B/utf8.o")"
CIBLES=$(ninja -C "$B" -t targets all | grep -oE '^ggml-(cpu-[a-z0-9_]+|vulkan):' | tr -d : | sort -u)
ninja -C "$B" -j "$J" whisper-cli $CIBLES
g++ -O2 -I"$SRC/ggml/include" "$ICI/gpus.cpp" "$B/utf8.o" -o "$B/bin/gpus.exe" \
  -L"$B/ggml/src" -lggml -lggml-base
rm -f "$SORTIE"/*.exe "$SORTIE"/*.dll
cp "$B"/bin/whisper-cli.exe "$B"/bin/gpus.exe "$B"/bin/*.dll "$SORTIE/"
cp /ucrt64/bin/{libstdc++-6,libgcc_s_seh-1,libwinpthread-1}.dll "$SORTIE/"
strip "$SORTIE"/{whisper-cli,gpus}.exe "$SORTIE"/*ggml*.dll "$SORTIE"/*whisper*.dll
{ echo "whisper.cpp v1.9.6 - https://github.com/ggml-org/whisper.cpp"; echo; cat "$SRC/LICENSE"
  echo; echo "libstdc++, libgcc : GPL v3 avec exception GCC Runtime Library 3.1 (https://gcc.gnu.org)"
  echo "winpthreads : licence MIT (https://www.mingw-w64.org)"; } > "$SORTIE/LICENCES.txt"
ls -la "$SORTIE"
