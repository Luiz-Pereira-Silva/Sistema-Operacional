import getpass
import shlex
import os
import pickle
import tempfile
from pathlib import Path
import numpy as np
import comandos_memoria as mem
import diagnostico as diag
import metodos_arquivos as file
import metodos_diretorios as dir
import criptografia as cripto
import antivirus
from gerenciador_io import GerenciadorIO
from seguranca import (
    GerenciadorUsuarios, Sessao, PermissaoNegada,
    LER, ESCREVER, EXECUTAR, formatar_permissoes
)

# O arquivo de estado fica ao lado deste módulo, na raiz do projeto.
ARQUIVO_PERSISTENCIA_PADRAO = Path(__file__).resolve().parent / "super_bloco.pkl"


class Super_bloco:
    def __init__(self, num_molduras=None, arquivo_persistencia=None):
        self.arquivo_persistencia = Path(
            arquivo_persistencia or ARQUIVO_PERSISTENCIA_PADRAO
        ).resolve()

        self.bitmap_blocos = np.zeros(25, dtype=np.uint8)
        self.blocos = np.zeros((25, file.tamanho_bloco), dtype=np.uint8)
        self.bitmap_inodes = np.zeros(10, dtype=np.uint8)
        self.tabela_inodes = [None] * len(self.bitmap_inodes)
        self.root = dir.Diretorio("/")
        self.usuarios = GerenciadorUsuarios()
        self.sessao = Sessao(self.usuarios)
        self.gerenciador_io = GerenciadorIO(self)
        mem.iniciar_memoria(self, num_molduras)

    @classmethod
    def carregar_ou_criar(cls, num_molduras=None, arquivo_persistencia=None):
        """
        Recupera o super-bloco salvo. Se ainda não existir um arquivo de estado,
        cria um super-bloco novo e grava seu estado inicial.
        """
        caminho = Path(
            arquivo_persistencia or ARQUIVO_PERSISTENCIA_PADRAO
        ).resolve()

        if caminho.exists():
            try:
                with caminho.open("rb") as arquivo:
                    super_bloco = pickle.load(arquivo)
            except (pickle.PickleError, EOFError, AttributeError, ImportError) as erro:
                raise RuntimeError(
                    f"Não foi possível carregar o estado salvo em '{caminho}': {erro}"
                ) from erro

            if not isinstance(super_bloco, cls):
                raise RuntimeError(
                    f"O arquivo '{caminho}' não contém um estado válido de Super_bloco."
                )

            # O caminho informado nesta execução prevalece sobre o caminho salvo.
            super_bloco.arquivo_persistencia = caminho
            return super_bloco

        super_bloco = cls(num_molduras, caminho)
        super_bloco.salvar()
        return super_bloco

    def salvar(self):
        """Salva o estado completo de forma atômica para reduzir risco de corrupção."""
        caminho = Path(self.arquivo_persistencia)
        caminho.parent.mkdir(parents=True, exist_ok=True)

        caminho_temporario = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=caminho.parent,
                prefix=f".{caminho.name}.",
                suffix=".tmp",
                delete=False
            ) as arquivo:
                caminho_temporario = Path(arquivo.name)
                pickle.dump(self, arquivo, protocol=pickle.HIGHEST_PROTOCOL)
                arquivo.flush()
                os.fsync(arquivo.fileno())

            os.replace(caminho_temporario, caminho)

        finally:
            if caminho_temporario is not None and caminho_temporario.exists():
                caminho_temporario.unlink()

def caminho_completo(caminho, nome):
    return caminho.rstrip("/") + "/" + nome

def procurar_objeto(alvo, nome, super_bloco):
    for ref in alvo.referencias:
        if ref.nome == nome:
            if isinstance(ref, file.Arquivo):
                return super_bloco.tabela_inodes[ref.inode_id]
            return ref
    raise ValueError("Objeto inexistente")

def gravar_conteudo(nome, conteudo, alvo, super_bloco):
    io = super_bloco.gerenciador_io
    inode = file.procurar_arquivo(nome, alvo, super_bloco)
    blocos_antigos = inode.blocos.copy()
    file.escrever_arquivo(nome, conteudo, alvo, super_bloco)
    io.limpar_blocos(set(blocos_antigos) - set(inode.blocos))
    io.gravar_arquivo(inode)
    return inode

def interpretar_comando(comando, diretorio_atual, super_bloco):
    io = super_bloco.gerenciador_io
    sessao = super_bloco.sessao

    try:
        partes = shlex.split(comando)
        if not partes:
            return diretorio_atual

        executar_string = partes[0]

        if mem.tratar(executar_string, partes, super_bloco):
            super_bloco.salvar()
            return diretorio_atual

        if diag.tratar(executar_string, partes, super_bloco):
            super_bloco.salvar()
            return diretorio_atual

        if executar_string == "mkdir":
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            sessao.verificar(alvo, ESCREVER, caminho)
            dir.criar_diretorio(alvo, nome, sessao.usuario.uid, sessao.usuario.gid)
            io.atualizar_metadados()

        elif executar_string == "touch":
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            sessao.verificar(alvo, ESCREVER, caminho)
            file.criar_arquivo(nome, alvo, super_bloco)
            io.atualizar_metadados()

        elif executar_string == "ls":
            alvo = procurar_diretorio(partes[1], super_bloco.root, sessao)
            sessao.verificar(alvo, LER, partes[1])
            io.ler_metadados()
            dir.listar_diretorio(alvo)

        elif executar_string == "echo":
            caminho, nome = partes[1], partes[2]
            string = " ".join(partes[3:])
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            inode = file.procurar_arquivo(nome, alvo, super_bloco)
            sessao.verificar(inode, ESCREVER, caminho_completo(caminho, nome))
            if inode.criptografado:
                raise ValueError("Arquivo criptografado: use 'decrypt' antes de escrever")
            blocos_antigos = inode.blocos.copy()

            file.escrever_arquivo(nome, string, alvo, super_bloco)

            blocos_liberados = set(blocos_antigos) - set(inode.blocos)
            io.limpar_blocos(blocos_liberados)
            io.gravar_arquivo(inode)

        elif executar_string == "cat":
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            inode = file.procurar_arquivo(nome, alvo, super_bloco)
            sessao.verificar(inode, LER, caminho_completo(caminho, nome))
            if inode.criptografado:
                bruto = io.ler_arquivo_bytes(inode)
                if len(partes) > 3:
                    claro = cripto.decifrar(
                        bruto, partes[3], inode.salt_cripto,
                        inode.nonce_cripto, inode.verificador_chave
                    )
                    print(claro.decode("utf-8"))
                else:
                    print("[CRIPTOGRAFADO] 0x" + bruto.hex().upper())
            else:
                print(io.ler_arquivo(inode))

        elif executar_string == "rmdir":
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            sessao.verificar(alvo, ESCREVER, caminho)
            dir.remover_diretorio(alvo, nome)
            io.atualizar_metadados()

        elif executar_string == "rm":
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            sessao.verificar(alvo, ESCREVER, caminho)
            inode = file.procurar_arquivo(nome, alvo, super_bloco)
            blocos_antigos = inode.blocos.copy()

            file.remover_arquivo(nome, alvo, super_bloco)

            io.limpar_blocos(blocos_antigos)
            io.atualizar_metadados()

        # ---------- comandos da etapa 3 ----------
        elif executar_string == "login":
            senha = partes[2] if len(partes) > 2 else getpass.getpass("Senha: ")
            usuario = super_bloco.usuarios.autenticar(partes[1], senha)
            sessao.usuario = usuario
            grupo = super_bloco.usuarios.nome_do_gid(usuario.gid)
            print(f"Autenticado com sucesso. Usuário: '{usuario.nome}' | "
                  f"Grupo: '{grupo}' | Modo: {sessao.modo}")

        elif executar_string == "whoami":
            print(f"{sessao.usuario.nome} ({sessao.modo})")

        elif executar_string == "groupadd":
            sessao.exigir_kernel("groupadd")
            super_bloco.usuarios.criar_grupo(partes[1])
            io.atualizar_metadados()
            print("Grupo criado com sucesso")

        elif executar_string == "useradd":
            sessao.exigir_kernel("useradd")
            nome, grupo = partes[1], partes[2]
            senha = partes[3] if len(partes) > 3 else getpass.getpass("Senha: ")
            super_bloco.usuarios.criar_usuario(nome, senha, grupo)
            io.atualizar_metadados()
            print("Usuário criado com sucesso")

        elif executar_string == "chmod":
            caminho, nome, modo = partes[1], partes[2], partes[3]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            objeto = procurar_objeto(alvo, nome, super_bloco)
            if sessao.usuario.uid not in (0, objeto.dono_uid):
                raise PermissaoNegada("apenas o proprietário ou o root pode alterar permissões")
            novo = int(modo, 8)
            if not 0 <= novo <= 0o777:
                raise ValueError("Modo inválido (use 3 dígitos octais, ex.: 750)")
            objeto.permissoes = novo
            io.atualizar_metadados()

        elif executar_string == "chown":
            sessao.exigir_kernel("chown")
            caminho, nome, dono = partes[1], partes[2], partes[3]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            objeto = procurar_objeto(alvo, nome, super_bloco)
            objeto.dono_uid = super_bloco.usuarios.uid_por_nome(dono)
            if len(partes) > 4:
                objeto.grupo_gid = super_bloco.usuarios.gid_por_nome(partes[4])
            io.atualizar_metadados()

        elif executar_string == "stat":
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            objeto = procurar_objeto(alvo, nome, super_bloco)
            u = super_bloco.usuarios
            print(f"Proprietário: {u.nome_do_uid(objeto.dono_uid)} (Grupo: {u.nome_do_gid(objeto.grupo_gid)})")
            print(f"Permissões  : {formatar_permissoes(objeto.permissoes)} ({objeto.permissoes:o})")

        elif executar_string == "encrypt":
            caminho, nome, chave = partes[1], partes[2], partes[3]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            inode = file.procurar_arquivo(nome, alvo, super_bloco)
            completo = caminho_completo(caminho, nome)
            sessao.verificar(inode, LER, completo)
            sessao.verificar(inode, ESCREVER, completo)
            if inode.criptografado:
                raise ValueError("Arquivo já está criptografado")
            claro = io.ler_arquivo_bytes(inode)
            cifrado, salt, nonce, verificador = cripto.cifrar(claro, chave)
            inode = gravar_conteudo(nome, cifrado, alvo, super_bloco)
            inode.criptografado = True
            inode.salt_cripto = salt
            inode.nonce_cripto = nonce
            inode.verificador_chave = verificador
            io.atualizar_metadados()
            if cifrado:
                previa = "0x" + cifrado[:8].hex().upper() + "..."
            else:
                previa = "(arquivo vazio)"
            print(f"Arquivo '{completo}' criptografado com sucesso.")
            print(f'Conteúdo gravado nos blocos físicos: "{previa} (Encrypted Ciphertext)"')

        elif executar_string == "decrypt":
            caminho, nome, chave = partes[1], partes[2], partes[3]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            inode = file.procurar_arquivo(nome, alvo, super_bloco)
            completo = caminho_completo(caminho, nome)
            sessao.verificar(inode, LER, completo)
            sessao.verificar(inode, ESCREVER, completo)
            if not inode.criptografado:
                raise ValueError("Arquivo não está criptografado")
            claro = cripto.decifrar(
                io.ler_arquivo_bytes(inode), chave, inode.salt_cripto,
                inode.nonce_cripto, inode.verificador_chave
            )
            inode = gravar_conteudo(nome, claro, alvo, super_bloco)
            inode.criptografado = False
            inode.salt_cripto = None
            inode.nonce_cripto = None
            inode.verificador_chave = None
            io.atualizar_metadados()
            print(f"Arquivo '{completo}' descriptografado com sucesso.")

        elif executar_string == "antivirus_scan":
            sessao.exigir_kernel("antivirus_scan")
            alvo = procurar_diretorio(partes[1], super_bloco.root, sessao)
            antivirus.varrer(super_bloco, alvo, partes[1])

        elif executar_string == "simular_ataque":
            sessao.exigir_kernel("simular_ataque")
            caminho, nome = partes[1], partes[2]
            alvo = procurar_diretorio(caminho, super_bloco.root, sessao)
            inode = file.procurar_arquivo(nome, alvo, super_bloco)
            bloco, disco, stripe = antivirus.simular_adulteracao(super_bloco, inode)
            print(f"[SIMULAÇÃO] Bloco lógico {bloco} adulterado diretamente no "
                  f"Disco {disco} (stripe {stripe}), sem passar pelo sistema de arquivos.")

        elif executar_string == "logs":
            sessao.exigir_kernel("logs")
            if sessao.log:
                for registro in sessao.log:
                    print(registro)
            else:
                print("(sem registros)")

        else:
            print("Comando inexistente")

        # Persistir somente depois que um comando de alteração terminar sem erro.
        comandos_que_alteram_estado = {
            "mkdir", "touch", "echo", "rmdir", "rm",
            "groupadd", "useradd", "chmod", "chown",
            "encrypt", "decrypt", "simular_ataque"
        }
        if executar_string in comandos_que_alteram_estado:
            super_bloco.salvar()

    except PermissaoNegada as erro:
        print(f"[NEGADO]: {erro}")
    except (ValueError, IndexError, IOError) as erro:
        print(f"Erro: {erro}")

    return diretorio_atual

def procurar_diretorio(caminho, diretorio_atual, sessao=None):
    if not caminho.startswith("/"):
        raise ValueError("O caminho deve ser absoluto")

    alvo = diretorio_atual
    if sessao:
        sessao.verificar(alvo, EXECUTAR, "/")
    if caminho == "/":
        return alvo

    percorrido = ""
    for nome in caminho.split("/"):
        if not nome:
            continue

        encontrado = None

        for referencia in alvo.referencias:
            if isinstance(referencia, dir.Diretorio) and referencia.nome == nome:
                encontrado = referencia
                break

        if encontrado is None:
            raise ValueError("Diretório inexistente")

        alvo = encontrado
        percorrido += "/" + nome
        if sessao:
            sessao.verificar(alvo, EXECUTAR, percorrido)

    return alvo