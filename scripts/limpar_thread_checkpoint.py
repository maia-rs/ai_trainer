"""Apaga todo o histórico de conversa de um thread do banco de checkpoints.

Uso no host onde o app roda (ou dentro do contêiner):

    python scripts/limpar_thread_checkpoint.py --thread 5599326493 [--db checkpoints.sqlite3]

Dados de negócio (usuários, treinos, execuções, avaliações) ficam no MySQL e
não são afetados — só a memória de conversa do agente é descartada.
Use quando o histórico acumulado estiver custando tokens em excesso ou
quando o estado estiver corrompido.
"""
from __future__ import annotations

import argparse
import sqlite3


def limpar(db_path: str, thread_id: str) -> int:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    try:
        # Descobre quais tabelas existem para ser compatível com qualquer versão
        tabelas_existentes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        candidatas = ("checkpoints", "checkpoint_writes", "checkpoint_blobs")
        total = 0
        for tabela in candidatas:
            if tabela in tabelas_existentes:
                cursor = conn.execute(
                    f"DELETE FROM {tabela} WHERE thread_id = ?", (thread_id,)
                )
                removidos = cursor.rowcount or 0
                total += removidos
                print(f"  {tabela}: {removidos} linhas removidas")
            else:
                print(f"  {tabela}: tabela não existe (ignorada)")
        conn.commit()
        return total
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thread", required=True, help="thread_id (número do WhatsApp)")
    parser.add_argument("--db", default="checkpoints.sqlite3", help="caminho do SQLite de checkpoints")
    args = parser.parse_args()

    removidos = limpar(args.db, args.thread)
    print(f"Thread {args.thread}: {removidos} linhas removidas de {args.db}")


if __name__ == "__main__":
    main()
