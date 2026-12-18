#!/bin/bash
set -euo pipefail
umask 022
export DEBIAN_FRONTEND=noninteractive
root=/opt/ground-station-decoders
stage=$(mktemp -d "$HOME/gs-engines.XXXXXXXX")
here=$(cd "$(dirname "$0")" && pwd)
echo "Derleme dizini $stage"
cd "$stage"
sudo -v
sudo apt-get update
sudo apt-get install -y --no-install-recommends git ca-certificates curl unzip build-essential cmake \
  gnuradio-dev python3-dev python3-venv python3-numpy python3-packaging python3-yaml python3-pygccxml \
  pybind11-dev libboost-dev libspdlog-dev libfmt-dev multimon-ng direwolf default-jre-headless
if [[ ! -x /usr/bin/gr_satellites ]]; then sudo apt-get install -y gr-satellites; fi
if [[ ! -x /usr/bin/satdump ]]; then sudo apt-get install -y satdump; fi
sudo mkdir -p "$root"
sudo install -d -m 700 -o "$(id -un)" -g "$(id -gn)" /var/lib/ground-station/{ssdv,audio-review}
if ! command -v ssdv >/dev/null; then
  # The former GitHub repository now contains only a relocation notice.
  git clone --depth=1 https://codeberg.org/fsphil/ssdv.git ssdv
  echo "SSDV $(git -C ssdv rev-parse HEAD)"
  if [[ -s ssdv/Makefile || -s ssdv/makefile || -s ssdv/GNUmakefile ]]; then
    make -C ssdv -j2
  elif [[ -s ssdv/CMakeLists.txt ]]; then
    cmake -S ssdv -B ssdv-build -DCMAKE_BUILD_TYPE=Release
    cmake --build ssdv-build --parallel 2 --target ssdv
    cp ssdv-build/ssdv ssdv/ssdv
  else
    echo "SSDV derleme dosyası bulunamadı. Kaynak dizini $stage/ssdv" >&2
    ls -la ssdv >&2
    exit 1
  fi
  [[ -x ssdv/ssdv ]] || { echo "SSDV programı üretilemedi" >&2; exit 1; }
  sudo install -m755 ssdv/ssdv /usr/local/bin/ssdv
fi
if ! /usr/bin/python3 -I "$here/../app/gr_lora_worker.py" --check; then
  git clone --depth=1 https://github.com/tapparelj/gr-lora_sdr.git
  cmake -S gr-lora_sdr -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$root/gr" \
      -DCMAKE_INSTALL_RPATH="$root/gr/lib;$root/gr/lib/aarch64-linux-gnu" \
      -DPYTHON_EXECUTABLE=/usr/bin/python3 -DPython3_EXECUTABLE=/usr/bin/python3 -DENABLE_DOXYGEN=OFF
  nice -n 10 cmake --build build --parallel 2
  DESTDIR="$stage/prefix" cmake --install build
  sudo mkdir -p "$root/gr"
  sudo cp -a "$stage/prefix$root/gr/." "$root/gr/"
  /usr/bin/python3 -I "$here/../app/gr_lora_worker.py" --check
fi
sudo touch "$root/gr-lora-ready"
if [[ ! -s "$root/kaitai.json" || ! -x "$root/venv/bin/python" ]] && [[ ! -f "$root/generated/process-installed" || ! -s "$root/generated/kaitai.json" || ! -x "$root/generated/venv/bin/python" ]]; then
  git clone --depth=1 https://gitlab.com/librespacefoundation/satnogs/satnogs-decoders.git satnogs
  curl -fsSL --retry 3 https://github.com/kaitai-io/kaitai_struct_compiler/releases/download/0.11/kaitai-struct-compiler-0.11.zip -o compiler.zip
  unzip -q compiler.zip
  python3 -m venv venv
  venv/bin/python -m pip install kaitaistruct==0.11 PyYAML
  target=$(venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/satnogsdecoders/decoder
  mkdir -p "$target"
  process=$(find satnogs -type d -path '*/satnogsdecoders/process' -print -quit)
  [[ -n "$process" ]] || { echo "SatNOGS process dizini bulunamadı" >&2; exit 1; }
  cp -R "$process" "$(dirname "$target")/process"
  find satnogs/ksy -name '*.ksy' -print0 | xargs -0 -n 300 kaitai-struct-compiler-0.11/bin/kaitai-struct-compiler \
      -t python --python-package satnogsdecoders.decoder -I satnogs/ksy --outdir "$target" || echo 'Kontrol edilebilir modüller deneniyor'
  venv/bin/python "$here/prepare_kaitai.py" kaitai.json
  sudo mkdir -p "$root/generated"
  sudo cp -a venv "$root/generated/"
  sudo install -m644 kaitai.json "$root/generated/kaitai.json"
  sudo touch "$root/generated/process-installed"
fi


# Install custom CONNECTA satellite profile
CONNECTA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

sudo install -m 0644     "$CONNECTA_ROOT/config/satyaml/CONNECTA_T1_2.yml"     /usr/lib/python3/dist-packages/satellites/satyaml/CONNECTA_T1_2.yml
