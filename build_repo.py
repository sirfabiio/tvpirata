"""Gera o repositório Kodi para GitHub Pages.

Uso:  python build_repo.py <utilizador-github> [nome-do-repositorio]
Cria:  zips/addons.xml, zips/addons.xml.md5, zips/<id>/<id>-<versão>.zip,
       repository.tvpirata-<versão>.zip na raiz e index.html (o link que o Kodi abre).
"""
import hashlib, os, re, shutil, sys, zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC, OUT = os.path.join(ROOT, 'src'), os.path.join(ROOT, 'zips')
SKIP = ('__pycache__', '.pyc', '.pyo', '.git')

def version_of(xml):
    return re.search(r'<addon[^>]*\sversion="([^"]+)"', xml).group(1)

def zip_addon(addon_id, folder, dest, xml_text):
    with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d not in SKIP]
            for f in files:
                if f.endswith(SKIP):
                    continue
                full = os.path.join(base, f)
                arc = os.path.join(addon_id, os.path.relpath(full, folder)).replace(os.sep, '/')
                if arc == addon_id + '/addon.xml':
                    z.writestr(arc, xml_text)
                else:
                    z.write(full, arc)

def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    user, repo = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else 'tvpirata')
    base = 'https://%s.github.io/%s/' % (user, repo)
    shutil.rmtree(OUT, ignore_errors=True)
    for f in os.listdir(ROOT):
        if f.startswith('repository.') and f.endswith('.zip'):
            os.remove(os.path.join(ROOT, f))
    os.makedirs(OUT)
    entries, repo_zip = [], None
    for addon_id in sorted(os.listdir(SRC)):
        folder = os.path.join(SRC, addon_id)
        with open(os.path.join(folder, 'addon.xml'), encoding='utf-8') as fh:
            xml = fh.read().replace('{BASE}', base)
        ver = version_of(xml)
        os.makedirs(os.path.join(OUT, addon_id))
        dest = os.path.join(OUT, addon_id, '%s-%s.zip' % (addon_id, ver))
        zip_addon(addon_id, folder, dest, xml)
        for asset in ('icon.png', 'fanart.jpg'):
            if os.path.exists(os.path.join(folder, asset)):
                shutil.copy(os.path.join(folder, asset), os.path.join(OUT, addon_id, asset))
        entries.append(re.sub(r'^<\?xml[^>]*\?>\s*', '', xml.strip()))
        if addon_id.startswith('repository.'):
            repo_zip = os.path.basename(dest)
            shutil.copy(dest, os.path.join(ROOT, repo_zip))
        print('  %s %s' % (addon_id, ver))
    addons_xml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<addons>\n%s\n</addons>\n' % '\n\n'.join(entries)
    with open(os.path.join(OUT, 'addons.xml'), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(addons_xml)
    with open(os.path.join(OUT, 'addons.xml.md5'), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(hashlib.md5(addons_xml.encode('utf-8')).hexdigest())
    with open(os.path.join(ROOT, 'index.html'), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write('<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>TV Pirata</title></head><body>\n'
                 '<a href="%s">%s</a>\n</body></html>\n' % (repo_zip, repo_zip))
    print('Fonte para o Kodi: ' + base)

if __name__ == '__main__':
    main()
