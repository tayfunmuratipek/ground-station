"""Index archived LRPT images without rewriting immutable reception pages."""
import json
import re
from pathlib import Path
from app.live_media import dark_weather_image


def index(public):
    paths = {m['path'] for group in json.loads((public/'passes.json').read_text())['passes']
             for item in group['items'] if item.get('protocol') == 'LRPT'
             for m in item.get('media') or [] if re.fullmatch(r'media/[a-f0-9]{64}\.(?:png|jpg)', m.get('path',''))}
    hidden = []
    for path in sorted(paths):
        source = public/path
        if source.is_symlink() or not source.resolve().is_relative_to(public.resolve()):
            raise ValueError(path)
        if dark_weather_image(source.read_bytes()):
            hidden.append(path)
    return hidden


if __name__ == '__main__':
    hidden = index(Path('web/data/public'))
    Path('web/assets/dark-lrpt.json').write_text(json.dumps(hidden,indent=2)+'\n')
    print('Gizlenen eski LRPT görseli',len(hidden))
