"""Runtime subset of FieldTrace blind12.sources."""
from retrieval.sources.archive import ROOT
CACHE = ROOT / '.data/blind12'
PINS = {
 'night': ('ccfos/nightingale','v9.4.1','.',1242,'d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c','9010e4836a76c6d0466a8f5d96856f1327a39603b64663e9818a6cc7eb04b752'),
 'coze': ('coze-dev/coze-studio','v0.5.1','backend',1013,'72cecff858a5a18662c5d9d1a4764c53ebc98317','81f3a3e11750753115d838b75218c8bb20d6e8e1683d2f3c6ba10b46a36a89ed'),
 'lake': ('apache/incubator-devlake','v1.0.3','backend',3229,'6282a4229b045c53584e19c2ab3489c778f0bcfa','3123ffdd757c17cf7680b9c8ed9a5e8aa21dcc40b903e63e4c84cfa899ffd808')
}

def archive(slug):
    return CACHE / (PINS[slug][0].split('/')[1]+'.zip')
