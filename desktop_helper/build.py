"""Build the distributable Windows helper using the installed .NET compiler."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def main():
    compiler = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    source = ROOT / 'desktop_helper/PrismOutlookHelper.cs'
    output = ROOT / 'assets/PRISM_Outlook_Helper.exe'
    version = re.search(r'const string HelperVersion = "(\d+\.\d+\.\d+)";',
                        source.read_text(encoding='utf-8')).group(1)
    subprocess.run([str(compiler), '/nologo', '/target:winexe', '/platform:anycpu', '/optimize+', '/codepage:65001',
        '/reference:Microsoft.CSharp.dll', '/reference:System.Web.Extensions.dll', '/reference:System.Windows.Forms.dll', '/reference:System.Drawing.dll', '/reference:System.Security.dll',
        '/out:' + str(output), str(source)], check=True)
    manifest = {'version': version, 'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
                'source_sha256': hashlib.sha256(source.read_bytes().replace(b'\r\n', b'\n')).hexdigest()}
    (ROOT / 'assets/outlook_helper_manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print('Built', output.name, '|', output.stat().st_size, 'bytes')


if __name__ == '__main__':
    main()
