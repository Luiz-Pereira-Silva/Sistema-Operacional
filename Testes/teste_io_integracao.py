import json
import os
import tempfile
import unittest
import inspect
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from gerenciador_io import GerenciadorIO
from interpretador import Super_bloco, interpretar_comando


class TestIntegracaoIO(unittest.TestCase):
    def setUp(self):
        # Isola o arquivo pickle: nada de tocar no disco_simulado.pkl real.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.caminho_disco = Path(self.tmp.name) / "disco_simulado.pkl"

        patcher = patch.object(GerenciadorIO, "ARQUIVO_DISCO", self.caminho_disco)
        patcher.start()
        self.addCleanup(patcher.stop)

        # Só depois do patch, para o RAID nascer no arquivo temporário.
        self.sb = Super_bloco()
        self.atual = self.sb.root
        self.io = self.sb.gerenciador_io

    def executar(self, comando):
        with redirect_stdout(StringIO()):
            self.atual = interpretar_comando(comando, self.atual, self.sb)

    # ---------- espiões na CLASSE (não sujam o objeto que vai para o pickle) ----------

    def espiar_metodo(self, objeto, nome):
        """Espiona um método na CLASSE do objeto (método comum ou @staticmethod),
        sem colocar nenhum mock dentro da instância que vai para o pickle."""
        classe = type(objeto)
        original = inspect.getattr_static(classe, nome)
        chamadas = []

        if isinstance(original, staticmethod):
            funcao = original.__func__

            def espiao(*args, **kwargs):
                chamadas.append(args)
                return funcao(*args, **kwargs)

            return patch.object(classe, nome, staticmethod(espiao)), chamadas

        def espiao(instancia, *args, **kwargs):
            chamadas.append(args)
            return original(instancia, *args, **kwargs)

        return patch.object(classe, nome, espiao), chamadas

    # ---------- helpers de persistência ----------

    def raid_recarregado(self):
        """Simula reabrir o programa: novo GerenciadorIO lendo o pickle do disco."""
        return GerenciadorIO(self.sb).raid

    def metadados_do_pickle(self):
        raid = self.raid_recarregado()
        bruto = b"".join(
            raid.read_block(25 + i) for i in range(self.io.metadata_blocks)
        )
        return json.loads(bruto.rstrip(b"\x00").decode("utf-8"))

    # ---------- testes de escrita / escalonamento ----------

    def test_touch_gera_escrita_de_metadados(self):
        print("\n========== TESTE TOUCH ==========")
        patch_escrita, escritas = self.espiar_metodo(self.io.raid, "write_block")
        patch_sched, escalonamentos = self.espiar_metodo(self.io.scheduler, "schedule")

        with patch_escrita, patch_sched:
            self.executar("touch / teste.txt")

        blocos = [args[0] for args in escritas]
        print("Blocos escritos:", blocos)
        self.assertTrue(blocos)
        self.assertTrue(escalonamentos)
        self.assertTrue(any(b >= 25 for b in blocos))

    def test_echo_gera_escrita_de_dados(self):
        print("\n========== TESTE ECHO ==========")
        self.executar("touch / teste.txt")
        patch_escrita, escritas = self.espiar_metodo(self.io.raid, "write_block")
        patch_sched, escalonamentos = self.espiar_metodo(self.io.scheduler, "schedule")

        with patch_escrita, patch_sched:
            self.executar("echo / teste.txt Olá mundo")

        inode = self.sb.tabela_inodes[0]
        blocos = [args[0] for args in escritas]
        dados_corretos = all(
            self.io.raid.read_block(b) == self.sb.blocos[b].tobytes()
            for b in inode.blocos
        )

        print("Blocos de dados:", inode.blocos)
        print("Blocos escritos:", blocos)
        self.assertTrue(blocos)
        self.assertTrue(escalonamentos)
        self.assertTrue(any(b in inode.blocos for b in blocos))
        self.assertTrue(any(b >= 25 for b in blocos))
        self.assertTrue(dados_corretos)

    # ---------- testes de persistência (pickle) ----------

    def test_disco_e_criado_ao_iniciar(self):
        self.assertTrue(self.caminho_disco.exists())

    def test_echo_persiste_dados_no_pickle(self):
        print("\n========== TESTE PERSISTÊNCIA ECHO ==========")
        self.executar("touch / teste.txt")
        self.executar("echo / teste.txt Olá mundo")

        inode = self.sb.tabela_inodes[0]
        raid = self.raid_recarregado()

        self.assertTrue(inode.blocos)
        for b in inode.blocos:
            self.assertEqual(raid.read_block(b), self.sb.blocos[b].tobytes())

    def test_touch_persiste_metadados_no_pickle(self):
        print("\n========== TESTE PERSISTÊNCIA TOUCH ==========")
        self.executar("touch / teste.txt")

        metadados = self.metadados_do_pickle()
        nomes = [r.get("nome") for r in metadados["root"]["referencias"]]

        self.assertIn("teste.txt", nomes)

    def test_pickle_e_gravado_de_forma_atomica(self):
        self.executar("touch / teste.txt")
        self.executar("echo / teste.txt Olá mundo")

        # Nenhum .tmp deve sobrar no diretório depois das gravações.
        arquivos = os.listdir(self.tmp.name)
        self.assertEqual(arquivos, [self.caminho_disco.name])


if __name__ == "__main__":
    unittest.main(verbosity=2)