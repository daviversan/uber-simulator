"""Relatório diário de motoristas por cidade (use case 4), orquestrado pelo Temporal.

    data.py        tipos que viajam entre workflow e activities
    activities.py  o trabalho com efeito colateral (banco, HTTP, disco, e-mail)
    pdf.py         monta o PDF (função pura: dados -> bytes)
    workflows.py   a receita: em que ordem chamar as activities, e o que fazer se falharem
    worker.py      o processo que executa tudo isso e cria a Schedule da meia-noite
    cli.py         dispara um relatório na mão e espera o resultado
"""
