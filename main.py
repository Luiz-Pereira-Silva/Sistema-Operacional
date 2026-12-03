import sys

from interpretador import interpretar_comando, Super_bloco

# uso: python main.py [--frames N]
frames = int(sys.argv[sys.argv.index("--frames") + 1]) if "--frames" in sys.argv else None

super_bloco = Super_bloco.carregar_ou_criar(num_molduras=frames)
diretorio_atual = super_bloco.root   # root do objeto já carregado

try:
    while True:
        try:
            comando = input(f"{diretorio_atual}: ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if comando.strip() in ("exit", "sair"):
            break
        diretorio_atual = interpretar_comando(comando, diretorio_atual, super_bloco)
finally:
    super_bloco.salvar()   # garante o estado final mesmo com Ctrl+C