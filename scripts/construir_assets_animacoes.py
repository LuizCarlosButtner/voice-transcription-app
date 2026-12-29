#!/usr/bin/env python3
"""
Constrói todos os ativos vetoriais SVG (100% licença limpa, versões inspiradas sem marca registrada)
e rasteriza cada um em PNG 128x128 @2x transparente via motor CoreGraphics/WebKit nativo do macOS
(`qlmanage`), gerando também uma prancha de revisão visual (`contact_sheet.png`) fora do Git.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

RAIZ = Path(__file__).resolve().parent.parent
DIR_ASSETS = RAIZ / "assets" / "animacoes"
DIR_SVG = DIR_ASSETS / "svg"
DIR_PNG = DIR_ASSETS / "png"

# Todos os 15 personagens/estilos com arte SVG multicamadas (gradientes, sombras e brilho especular)
ARTE_SVG_PERSONAGENS: dict[str, str] = {
    "raio": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <radialGradient id="gR" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#e0f2fe" stop-opacity="0.85"/>
      <stop offset="55%" stop-color="#38bdf8" stop-opacity="0.32"/>
      <stop offset="100%" stop-color="#0284c7" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="bolt" x1="20%" y1="0%" x2="80%" y2="100%">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="45%" stop-color="#7dd3fc"/>
      <stop offset="100%" stop-color="#0ea5e9"/>
    </linearGradient>
  </defs>
  <circle cx="64" cy="64" r="56" fill="url(#gR)"/>
  <path d="M74 10 L32 68 H60 L48 118 L98 56 H68 Z" fill="url(#bolt)" stroke="#e0f2fe" stroke-width="3" stroke-linejoin="round"/>
  <path d="M70 22 L43 62 H64 L56 102 L86 60 H65 Z" fill="#ffffff" opacity="0.65"/>
  <circle cx="28" cy="36" r="4" fill="#bae6fd"/><circle cx="102" cy="88" r="3.5" fill="#7dd3fc"/>
</svg>""",

    "cachorro": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="peloDog" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#f59e0b"/><stop offset="100%" stop-color="#d97706"/>
    </linearGradient>
    <linearGradient id="cremeDog" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#fef3c7"/><stop offset="100%" stop-color="#fde68a"/>
    </linearGradient>
  </defs>
  <path d="M26 52 L18 18 L50 34 Z" fill="#b45309" stroke="#78350f" stroke-width="3" stroke-linejoin="round"/>
  <path d="M102 52 L110 18 L78 34 Z" fill="#b45309" stroke="#78350f" stroke-width="3" stroke-linejoin="round"/>
  <path d="M27 46 L23 26 L44 36 Z" fill="#fde68a"/>
  <path d="M101 46 L105 26 L84 36 Z" fill="#fde68a"/>
  <ellipse cx="64" cy="68" rx="42" ry="38" fill="url(#peloDog)" stroke="#78350f" stroke-width="3"/>
  <path d="M26 70 Q38 56 54 68 Q64 56 74 68 Q90 56 102 70 Q100 104 64 106 Q28 104 26 70 Z" fill="url(#cremeDog)"/>
  <ellipse cx="47" cy="60" rx="5.5" ry="6.5" fill="#1e1b4b"/><circle cx="49" cy="58" r="2" fill="#fff"/>
  <ellipse cx="81" cy="60" rx="5.5" ry="6.5" fill="#1e1b4b"/><circle cx="83" cy="58" r="2" fill="#fff"/>
  <ellipse cx="64" cy="74" rx="8.5" ry="6" fill="#1f2937"/><ellipse cx="62" cy="72.5" rx="2.5" ry="1.5" fill="#9ca3af"/>
  <path d="M55 83 Q64 90 73 83" fill="none" stroke="#78350f" stroke-width="3" stroke-linecap="round"/>
  <path d="M59 86 Q64 97 69 86 Z" fill="#fb7185"/>
  <rect x="40" y="102" width="48" height="10" rx="5" fill="#ef4444" stroke="#991b1b" stroke-width="2"/>
  <circle cx="64" cy="112" r="5" fill="#facc15" stroke="#a16207" stroke-width="2"/>
</svg>""",

    "gato": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="catFur" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#fb923c"/><stop offset="100%" stop-color="#ea580c"/>
    </linearGradient>
  </defs>
  <path d="M26 54 L20 16 L54 34 Z" fill="url(#catFur)" stroke="#7c2d12" stroke-width="3" stroke-linejoin="round"/>
  <path d="M102 54 L108 16 L74 34 Z" fill="url(#catFur)" stroke="#7c2d12" stroke-width="3" stroke-linejoin="round"/>
  <path d="M28 47 L25 25 L46 36 Z" fill="#fda4af"/>
  <path d="M100 47 L103 25 L82 36 Z" fill="#fda4af"/>
  <ellipse cx="64" cy="70" rx="43" ry="37" fill="url(#catFur)" stroke="#7c2d12" stroke-width="3"/>
  <ellipse cx="64" cy="83" rx="26" ry="20" fill="#ffedd5"/>
  <path d="M58 35 L64 46 L70 35" fill="none" stroke="#9a3412" stroke-width="3.5" stroke-linecap="round"/>
  <ellipse cx="46" cy="64" rx="7" ry="8" fill="#10b981" stroke="#064e3b" stroke-width="2"/>
  <ellipse cx="46" cy="64" rx="2.6" ry="6" fill="#0f172a"/><circle cx="48" cy="61" r="2" fill="#fff"/>
  <ellipse cx="82" cy="64" rx="7" ry="8" fill="#10b981" stroke="#064e3b" stroke-width="2"/>
  <ellipse cx="82" cy="64" rx="2.6" ry="6" fill="#0f172a"/><circle cx="84" cy="61" r="2" fill="#fff"/>
  <polygon points="58,76 70,76 64,83" fill="#f43f5e"/>
  <path d="M55 86 Q60 91 64 85 Q68 91 73 86" fill="none" stroke="#7c2d12" stroke-width="2.6" stroke-linecap="round"/>
  <g stroke="#fff7ed" stroke-width="2.4" stroke-linecap="round">
    <line x1="14" y1="74" x2="36" y2="77"/><line x1="14" y1="84" x2="36" y2="83"/>
    <line x1="114" y1="74" x2="92" y2="77"/><line x1="114" y1="84" x2="92" y2="83"/>
  </g>
</svg>""",

    "vaca": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <path d="M34 34 Q24 14 40 16 Q42 26 46 32 Z" fill="#fde68a" stroke="#92400e" stroke-width="2.5"/>
  <path d="M94 34 Q104 14 88 16 Q86 26 82 32 Z" fill="#fde68a" stroke="#92400e" stroke-width="2.5"/>
  <ellipse cx="22" cy="52" rx="14" ry="8" transform="rotate(-18 22 52)" fill="#1f2937"/>
  <ellipse cx="106" cy="52" rx="14" ry="8" transform="rotate(18 106 52)" fill="#f8fafc" stroke="#334155" stroke-width="2.5"/>
  <ellipse cx="64" cy="62" rx="38" ry="36" fill="#f8fafc" stroke="#334155" stroke-width="3"/>
  <path d="M36 40 Q52 34 54 54 Q42 64 30 56 Z" fill="#1e293b"/>
  <circle cx="88" cy="48" r="10" fill="#1e293b"/>
  <circle cx="48" cy="58" r="5" fill="#0f172a"/><circle cx="49.5" cy="56.5" r="1.8" fill="#fff"/>
  <circle cx="80" cy="58" r="5" fill="#0f172a"/><circle cx="81.5" cy="56.5" r="1.8" fill="#fff"/>
  <ellipse cx="64" cy="86" rx="34" ry="22" fill="#fda4af" stroke="#be123c" stroke-width="2.8"/>
  <ellipse cx="50" cy="84" rx="5" ry="7" fill="#881337"/><ellipse cx="78" cy="84" rx="5" ry="7" fill="#881337"/>
  <path d="M54 96 Q64 103 74 96" fill="none" stroke="#881337" stroke-width="2.8" stroke-linecap="round"/>
</svg>""",

    "alien": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <radialGradient id="alienSkin" cx="40%" cy="30%" r="70%">
      <stop offset="0%" stop-color="#bef264"/><stop offset="65%" stop-color="#4ade80"/><stop offset="100%" stop-color="#15803d"/>
    </radialGradient>
  </defs>
  <path d="M44 28 Q34 12 26 16" fill="none" stroke="#22c55e" stroke-width="4" stroke-linecap="round"/>
  <circle cx="25" cy="16" r="6" fill="#a3e635" stroke="#166534" stroke-width="2"/>
  <path d="M84 28 Q94 12 102 16" fill="none" stroke="#22c55e" stroke-width="4" stroke-linecap="round"/>
  <circle cx="103" cy="16" r="6" fill="#a3e635" stroke="#166534" stroke-width="2"/>
  <path d="M64 18 C96 18 106 48 96 76 C88 98 76 112 64 114 C52 112 40 98 32 76 C22 48 32 18 64 18 Z" fill="url(#alienSkin)" stroke="#14532d" stroke-width="3"/>
  <ellipse cx="47" cy="64" rx="14" ry="19" transform="rotate(-24 47 64)" fill="#090d16"/>
  <ellipse cx="81" cy="64" rx="14" ry="19" transform="rotate(24 81 64)" fill="#090d16"/>
  <ellipse cx="43" cy="57" rx="4" ry="7" transform="rotate(-24 43 57)" fill="#e0f2fe" opacity="0.85"/>
  <ellipse cx="77" cy="57" rx="4" ry="7" transform="rotate(24 77 57)" fill="#e0f2fe" opacity="0.85"/>
  <path d="M54 92 Q64 99 74 92" fill="none" stroke="#14532d" stroke-width="3" stroke-linecap="round"/>
</svg>""",

    "papagaio": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="pBody" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#22c55e"/><stop offset="100%" stop-color="#059669"/>
    </linearGradient>
  </defs>
  <path d="M48 24 Q58 8 72 16 Q66 26 60 28 Z" fill="#ef4444"/>
  <path d="M34 76 C34 36 52 20 76 26 C94 30 100 50 94 74 C88 96 70 112 44 114 C36 104 34 90 34 76 Z" fill="url(#pBody)" stroke="#064e3b" stroke-width="3"/>
  <path d="M40 72 Q62 66 76 92 Q54 104 40 94 Z" fill="#2563eb" stroke="#1e3a8a" stroke-width="2.5"/>
  <path d="M48 76 Q64 74 72 88" fill="none" stroke="#facc15" stroke-width="4" stroke-linecap="round"/>
  <circle cx="72" cy="46" r="13" fill="#fefce8"/>
  <circle cx="74" cy="46" r="5.5" fill="#0f172a"/><circle cx="76" cy="44" r="2" fill="#fff"/>
  <path d="M84 44 C104 42 114 56 106 72 C98 62 90 60 82 60 Z" fill="#f59e0b" stroke="#92400e" stroke-width="2.5" stroke-linejoin="round"/>
  <path d="M84 58 C94 58 98 64 95 70 C88 68 83 64 84 58 Z" fill="#334155"/>
</svg>""",

    "cobra": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="snakeG" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#4ade80"/><stop offset="100%" stop-color="#15803d"/>
    </linearGradient>
  </defs>
  <path d="M22 96 C22 72 52 72 56 88 C60 104 96 106 102 84 C108 62 76 58 68 42" fill="none" stroke="url(#snakeG)" stroke-width="18" stroke-linecap="round"/>
  <path d="M22 96 C22 72 52 72 56 88 C60 104 96 106 102 84 C108 62 76 58 68 42" fill="none" stroke="#bbf7d0" stroke-width="4" stroke-dasharray="6 10" stroke-linecap="round"/>
  <ellipse cx="64" cy="36" rx="22" ry="16" fill="url(#snakeG)" stroke="#14532d" stroke-width="3"/>
  <circle cx="56" cy="32" r="4.5" fill="#facc15" stroke="#713f12" stroke-width="1.5"/><circle cx="56" cy="32" r="2" fill="#0f172a"/>
  <circle cx="72" cy="32" r="4.5" fill="#facc15" stroke="#713f12" stroke-width="1.5"/><circle cx="72" cy="32" r="2" fill="#0f172a"/>
  <path d="M42 38 L24 38 M24 38 L16 32 M24 38 L16 44" fill="none" stroke="#f43f5e" stroke-width="3" stroke-linecap="round"/>
</svg>""",

    "pedra": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="rockA" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#cbd5e1"/><stop offset="55%" stop-color="#64748b"/><stop offset="100%" stop-color="#334155"/>
    </linearGradient>
  </defs>
  <polygon points="36,24 84,18 110,48 102,94 64,110 24,92 18,52" fill="url(#rockA)" stroke="#1e293b" stroke-width="3.5" stroke-linejoin="round"/>
  <polygon points="36,24 84,18 72,54 30,52" fill="#e2e8f0" opacity="0.55"/>
  <polygon points="72,54 110,48 102,94 64,110" fill="#1e293b" opacity="0.35"/>
  <path d="M46 42 L62 66 L54 84" fill="none" stroke="#1e293b" stroke-width="2.5" stroke-linecap="round" opacity="0.6"/>
</svg>""",

    "marreta": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="steelM" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#e2e8f0"/><stop offset="50%" stop-color="#64748b"/><stop offset="100%" stop-color="#1e293b"/>
    </linearGradient>
    <linearGradient id="woodM" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#d97706"/><stop offset="100%" stop-color="#78350f"/>
    </linearGradient>
  </defs>
  <g transform="rotate(-38 64 64)">
    <rect x="57" y="42" width="14" height="76" rx="5" fill="url(#woodM)" stroke="#451a03" stroke-width="2.8"/>
    <rect x="26" y="14" width="76" height="34" rx="7" fill="url(#steelM)" stroke="#0f172a" stroke-width="3"/>
    <rect x="34" y="20" width="60" height="8" rx="3" fill="#f8fafc" opacity="0.45"/>
  </g>
</svg>""",

    "martelo_trovao": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="uru" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#f1f5f9"/><stop offset="45%" stop-color="#94a3b8"/><stop offset="100%" stop-color="#334155"/>
    </linearGradient>
    <linearGradient id="couro" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#92400e"/><stop offset="100%" stop-color="#451a03"/>
    </linearGradient>
  </defs>
  <g transform="rotate(-32 64 64)">
    <path d="M58 106 Q64 122 70 106" fill="none" stroke="#78350f" stroke-width="4"/>
    <rect x="57" y="52" width="14" height="56" rx="4" fill="url(#couro)" stroke="#292524" stroke-width="2.5"/>
    <line x1="57" y1="64" x2="71" y2="68" stroke="#d97706" stroke-width="2.5"/>
    <line x1="57" y1="78" x2="71" y2="82" stroke="#d97706" stroke-width="2.5"/>
    <line x1="57" y1="92" x2="71" y2="96" stroke="#d97706" stroke-width="2.5"/>
    <polygon points="30,14 98,14 106,24 106,46 98,54 30,54 22,46 22,24" fill="url(#uru)" stroke="#0f172a" stroke-width="3" stroke-linejoin="round"/>
    <polygon points="34,18 94,18 99,24 29,24" fill="#ffffff" opacity="0.6"/>
    <!-- Runas nórdicas brilhando em ciano elétrico -->
    <path d="M44 28 L44 42 M44 35 L52 28 M44 35 L52 42 M64 26 L60 35 H68 L63 44 M78 28 L86 35 L78 42" fill="none" stroke="#38bdf8" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>
  </g>
</svg>""",

    "bloquinho": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="brickTop" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#f87171"/><stop offset="100%" stop-color="#dc2626"/>
    </linearGradient>
    <linearGradient id="brickSide" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#dc2626"/><stop offset="100%" stop-color="#991b1b"/>
    </linearGradient>
  </defs>
  <!-- Peça isométrica genérica 2x4 (8 pinos alinhados, sem marca registrada) -->
  <polygon points="64,30 116,56 64,82 12,56" fill="url(#brickTop)" stroke="#7f1d1d" stroke-width="2.6" stroke-linejoin="round"/>
  <polygon points="12,56 64,82 64,110 12,84" fill="url(#brickSide)" stroke="#7f1d1d" stroke-width="2.6" stroke-linejoin="round"/>
  <polygon points="116,56 64,82 64,110 116,84" fill="#7f1d1d" stroke="#450a0a" stroke-width="2.6" stroke-linejoin="round"/>
  <g fill="#ef4444" stroke="#7f1d1d" stroke-width="1.8">
    <ellipse cx="32" cy="54" rx="7" ry="4"/><ellipse cx="47" cy="46.5" rx="7" ry="4"/>
    <ellipse cx="62" cy="39" rx="7" ry="4"/><ellipse cx="77" cy="46.5" rx="7" ry="4"/>
    <ellipse cx="47" cy="61.5" rx="7" ry="4"/><ellipse cx="62" cy="54" rx="7" ry="4"/>
    <ellipse cx="77" cy="61.5" rx="7" ry="4"/><ellipse cx="92" cy="54" rx="7" ry="4"/>
  </g>
  <g fill="#fca5a5" opacity="0.7">
    <ellipse cx="30.5" cy="52.8" rx="2.6" ry="1.2"/><ellipse cx="45.5" cy="45.3" rx="2.6" ry="1.2"/>
    <ellipse cx="60.5" cy="37.8" rx="2.6" ry="1.2"/><ellipse cx="75.5" cy="45.3" rx="2.6" ry="1.2"/>
    <ellipse cx="45.5" cy="60.3" rx="2.6" ry="1.2"/><ellipse cx="60.5" cy="52.8" rx="2.6" ry="1.2"/>
    <ellipse cx="75.5" cy="60.3" rx="2.6" ry="1.2"/><ellipse cx="90.5" cy="52.8" rx="2.6" ry="1.2"/>
  </g>
</svg>""",

    "guerreiro_energia": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <radialGradient id="auraKi" cx="50%" cy="52%" r="50%">
      <stop offset="0%" stop-color="#fde047" stop-opacity="0.72"/>
      <stop offset="58%" stop-color="#f59e0b" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="esferaKi" cx="45%" cy="45%" r="55%">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="48%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#0284c7" stop-opacity="0.15"/>
    </radialGradient>
  </defs>
  <circle cx="64" cy="64" r="58" fill="url(#auraKi)"/>
  <!-- Cabelo dourado espetado icônico (inspiração original sem marca) -->
  <path d="M40 46 L22 30 L45 34 L43 10 L61 24 L74 8 L79 26 L102 18 L89 39 L106 46 L86 52 L42 52 Z" fill="#facc15" stroke="#a16207" stroke-width="2.6" stroke-linejoin="round"/>
  <!-- Rosto determinado -->
  <path d="M47 46 H81 L77 65 Q64 73 51 65 Z" fill="#fed7aa" stroke="#9a3412" stroke-width="2.2"/>
  <path d="M51 54 L60 56 M77 54 L68 56" stroke="#854d0e" stroke-width="2.5" stroke-linecap="round"/>
  <circle cx="56" cy="58" r="2.2" fill="#0d9488"/><circle cx="72" cy="58" r="2.2" fill="#0d9488"/>
  <!-- Tronco, ombros e braços em pose de energia -->
  <path d="M32 78 Q42 68 52 70 H76 Q86 68 96 78 L88 112 H40 Z" fill="#f97316" stroke="#9a3412" stroke-width="2.6" stroke-linejoin="round"/>
  <path d="M52 70 L64 84 L76 70 Z" fill="#1d4ed8"/>
  <rect x="42" y="99" width="44" height="7" rx="3" fill="#1d4ed8"/>
  <path d="M33 82 Q44 92 52 90 M95 82 Q84 92 76 90" fill="none" stroke="#fed7aa" stroke-width="7" stroke-linecap="round"/>
  <path d="M44 86 L49 91 M84 86 L79 91" stroke="#1d4ed8" stroke-width="5" stroke-linecap="round"/>
  <!-- Esfera de ki azul-elétrico entre as mãos -->
  <circle cx="64" cy="89" r="17" fill="url(#esferaKi)"/>
  <circle cx="64" cy="89" r="7.5" fill="#ffffff"/>
</svg>""",

    "mago": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="hatM" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#6366f1"/><stop offset="100%" stop-color="#312e81"/>
    </linearGradient>
  </defs>
  <!-- Chapéu pontudo estrelado -->
  <path d="M22 60 Q64 48 106 60 Q64 68 22 60 Z" fill="#312e81" stroke="#1e1b4b" stroke-width="2.6"/>
  <path d="M36 56 L68 10 L92 56 Z" fill="url(#hatM)" stroke="#1e1b4b" stroke-width="2.8" stroke-linejoin="round"/>
  <path d="M40 54 Q64 47 88 54" fill="none" stroke="#facc15" stroke-width="4.5"/>
  <circle cx="64" cy="30" r="3" fill="#fef08a"/><circle cx="74" cy="42" r="2.2" fill="#fde047"/>
  <!-- Rosto e barba prateada -->
  <ellipse cx="64" cy="72" rx="18" ry="14" fill="#fed7aa"/>
  <circle cx="57" cy="70" r="2.6" fill="#0f172a"/><circle cx="71" cy="70" r="2.6" fill="#0f172a"/>
  <path d="M44 76 Q64 118 84 76 Q74 84 64 80 Q54 84 44 76 Z" fill="#e2e8f0" stroke="#64748b" stroke-width="2.4"/>
  <!-- Cajado mágico com cristal -->
  <line x1="104" y1="36" x2="104" y2="114" stroke="#78350f" stroke-width="6" stroke-linecap="round"/>
  <polygon points="104,16 115,30 104,44 93,30" fill="#38bdf8" stroke="#e0f2fe" stroke-width="2"/>
</svg>""",

    "carro": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="carRed" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#fb7185"/><stop offset="45%" stop-color="#ef4444"/><stop offset="100%" stop-color="#991b1b"/>
    </linearGradient>
    <linearGradient id="glassC" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#bae6fd"/><stop offset="100%" stop-color="#0284c7"/>
    </linearGradient>
  </defs>
  <ellipse cx="64" cy="96" rx="50" ry="7" fill="#0f172a" opacity="0.35"/>
  <path d="M14 78 L20 60 Q28 54 42 52 L54 38 Q74 34 94 42 L106 56 Q116 60 116 74 V84 H14 Z" fill="url(#carRed)" stroke="#7f1d1d" stroke-width="2.8" stroke-linejoin="round"/>
  <path d="M48 54 L57 42 Q74 39 90 46 L98 56 Z" fill="url(#glassC)" stroke="#0c4a6e" stroke-width="2"/>
  <rect x="16" y="64" width="9" height="7" rx="3" fill="#fef08a"/>
  <rect x="108" y="64" width="7" height="7" rx="2" fill="#fca5a5"/>
  <circle cx="36" cy="84" r="13" fill="#1e293b" stroke="#0f172a" stroke-width="3"/><circle cx="36" cy="84" r="5.5" fill="#cbd5e1"/>
  <circle cx="94" cy="84" r="13" fill="#1e293b" stroke="#0f172a" stroke-width="3"/><circle cx="94" cy="84" r="5.5" fill="#cbd5e1"/>
</svg>""",

    "agua": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <radialGradient id="dropG" cx="38%" cy="35%" r="68%">
      <stop offset="0%" stop-color="#e0f2fe"/>
      <stop offset="45%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#0369a1"/>
    </radialGradient>
  </defs>
  <path d="M64 12 C64 12 24 58 24 80 C24 102 42 118 64 118 C86 118 104 102 104 80 C104 58 64 12 64 12 Z" fill="url(#dropG)" stroke="#075985" stroke-width="3"/>
  <path d="M44 68 Q40 84 48 96" fill="none" stroke="#ffffff" stroke-width="5" stroke-linecap="round" opacity="0.72"/>
  <circle cx="52" cy="56" r="4.5" fill="#ffffff" opacity="0.85"/>
</svg>""",
}


def rasterizar_svg_macos(caminho_svg: Path, destino_png: Path, tamanho: int = 128) -> bool:
    """Usa `qlmanage -t` nativo do macOS para converter SVG em PNG RGBA nítido."""
    with tempfile.TemporaryDirectory(prefix="vt_svg_build_") as pasta_tmp:
        subprocess.run(
            ["qlmanage", "-t", "-s", str(tamanho), "-o", pasta_tmp, str(caminho_svg)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        gerado = Path(pasta_tmp) / f"{caminho_svg.name}.png"
        if not gerado.exists():
            return False
        destino_png.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(gerado) as img:
            rgba = img.convert("RGBA").resize((tamanho, tamanho), Image.Resampling.LANCZOS)
            rgba.save(destino_png, format="PNG")
        return True


def gerar_prancha_contato(destino_prancha: Path) -> None:
    """Gera uma prancha 5x3 em fundo escuro para conferência visual de todos os 15 sprites."""
    colunas, linhas = 5, 3
    cel = 128
    prancha = Image.new("RGBA", (colunas * cel, linhas * cel), (15, 18, 26, 255))
    nomes = list(ARTE_SVG_PERSONAGENS.keys())
    for idx, nome in enumerate(nomes):
        png = DIR_PNG / f"{nome}.png"
        if not png.exists():
            continue
        with Image.open(png) as sprite:
            r = idx // colunas
            c = idx % colunas
            prancha.alpha_composite(sprite.convert("RGBA"), (c * cel, r * cel))
    destino_prancha.parent.mkdir(parents=True, exist_ok=True)
    prancha.save(destino_prancha, format="PNG")


def construir_todos() -> None:
    DIR_SVG.mkdir(parents=True, exist_ok=True)
    DIR_PNG.mkdir(parents=True, exist_ok=True)
    ok_total = 0
    for nome, svg_txt in ARTE_SVG_PERSONAGENS.items():
        arq_svg = DIR_SVG / f"{nome}.svg"
        arq_png = DIR_PNG / f"{nome}.png"
        arq_svg.write_text(svg_txt.strip() + "\n", encoding="utf-8")
        if rasterizar_svg_macos(arq_svg, arq_png, tamanho=128):
            ok_total += 1
        else:
            print(f"AVISO: falha ao rasterizar {nome}.svg")
    print(f"Assets construídos: {ok_total}/{len(ARTE_SVG_PERSONAGENS)} em {DIR_ASSETS}")


if __name__ == "__main__":
    import argparse

    analisador = argparse.ArgumentParser(
        description="Gera os 15 SVGs vetoriais e PNGs @2x (128x128) de animações de inserção."
    )
    analisador.add_argument(
        "--prancha",
        type=str,
        default="",
        help="Caminho opcional para salvar uma prancha de contato PNG para inspeção visual.",
    )
    args = analisador.parse_args()
    construir_todos()
    if args.prancha:
        gerar_prancha_contato(Path(args.prancha).expanduser())
