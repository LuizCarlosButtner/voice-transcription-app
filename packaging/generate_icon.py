import subprocess
from pathlib import Path

from PIL import Image, ImageDraw


def gerar_icone_aplicativo(caminho_saida_icns: Path) -> None:
    """Gera o arquivo de ícone `.icns` minimalista com ondas brancas puras estilo Gemini."""
    diretorio_conjunto_icones = caminho_saida_icns.parent / "AppIcon.iconset"
    diretorio_conjunto_icones.mkdir(parents=True, exist_ok=True)

    dimensao_base = 1024
    imagem_base = Image.new("RGBA", (dimensao_base, dimensao_base), (0, 0, 0, 0))
    desenhador = ImageDraw.Draw(imagem_base)

    # Fundo grafite fosco elegante no padrão macOS Sequoia
    desenhador.rounded_rectangle(
        [72, 72, 952, 952],
        radius=216,
        fill=(14, 16, 20, 255),
        outline=(255, 255, 255, 42),
        width=6,
    )

    # 9 barras verticais brancas puras em arco orgânico estilo Gemini Voice
    alturas_relativas = [0.20, 0.36, 0.56, 0.78, 0.96, 0.78, 0.56, 0.36, 0.20]
    largura_barra = 46
    espacamento = 30
    total_barras = len(alturas_relativas)
    largura_total = (total_barras * largura_barra) + ((total_barras - 1) * espacamento)
    inicio_x = (dimensao_base - largura_total) // 2
    centro_y = dimensao_base // 2
    altura_maxima = 520

    for indice, proporcao in enumerate(alturas_relativas):
        altura_barra = max(largura_barra, int(altura_maxima * proporcao))
        x0 = inicio_x + indice * (largura_barra + espacamento)
        y0 = centro_y - altura_barra // 2
        desenhador.rounded_rectangle(
            [x0, y0, x0 + largura_barra, y0 + altura_barra],
            radius=largura_barra // 2,
            fill=(255, 255, 255, 255),
        )

    resolucoes_icone = [
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    ]

    for dimensao, nome_arquivo in resolucoes_icone:
        imagem_redimensionada = imagem_base.resize(
            (dimensao, dimensao), Image.Resampling.LANCZOS
        )
        imagem_redimensionada.save(diretorio_conjunto_icones / nome_arquivo, "PNG")

    subprocess.run(
        [
            "iconutil",
            "-c",
            "icns",
            str(diretorio_conjunto_icones),
            "-o",
            str(caminho_saida_icns),
        ],
        check=True,
    )

    for arquivo_png in diretorio_conjunto_icones.glob("*.png"):
        arquivo_png.unlink()
    diretorio_conjunto_icones.rmdir()
    print(f"[OK] AppIcon.icns gerado com sucesso em: {caminho_saida_icns}")


if __name__ == "__main__":
    caminho_saida_padrao = Path(__file__).resolve().parent / "AppIcon.icns"
    gerar_icone_aplicativo(caminho_saida_padrao)
