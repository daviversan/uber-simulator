"""Testes da política de TTL do cache (função pura: sem Redis, sem rede).

Rodar:  docker compose exec weather python test_cache_policy.py
Os nomes test_* também funcionam com pytest, quando ele entrar no projeto (Fase 6).

Cenário: hoje é 27/11/2026 em São Paulo (UTC-3). O horário passado a cada teste
é o horário LOCAL da cidade, porque `day` é um dia do calendário local.
"""
import datetime as dt
import sys

from cache import cache_ttl_seconds

SP = dt.timezone(dt.timedelta(hours=-3))
HOUR, DAY = 3600, 86400


def at(day: int, hour: int, minute: int = 0, second: int = 0, micro: int = 0) -> dt.datetime:
    return dt.datetime(2026, 11, day, hour, minute, second, micro, tzinfo=SP)


def d(day: int) -> dt.date:
    return dt.date(2026, 11, day)


def test_passado_antigo_dura_30_dias():
    assert cache_ttl_seconds(d(25), at(27, 8)) == 30 * DAY   # anteontem
    assert cache_ttl_seconds(d(1), at(27, 8)) == 30 * DAY


def test_ontem_dura_3_horas():
    assert cache_ttl_seconds(d(26), at(27, 8)) == 3 * HOUR


def test_ontem_e_relativo_ao_dia_local():
    # 00:30 do dia 28: "ontem" passou a ser o 27, e o 26 virou passado antigo.
    assert cache_ttl_seconds(d(27), at(28, 0, 30)) == 3 * HOUR
    assert cache_ttl_seconds(d(26), at(28, 0, 30)) == 30 * DAY


def test_hoje_dura_1_hora_no_maximo():
    assert cache_ttl_seconds(d(27), at(27, 8)) == HOUR
    assert cache_ttl_seconds(d(27), at(27, 0, 1)) == HOUR


def test_hoje_perto_da_meia_noite_encurta():
    assert cache_ttl_seconds(d(27), at(27, 23, 30)) == 30 * 60
    assert cache_ttl_seconds(d(27), at(27, 23, 59)) == 60


def test_hoje_nunca_atravessa_a_meia_noite_local():
    for hour, minute in [(0, 0), (6, 15), (12, 0), (22, 59), (23, 30), (23, 59)]:
        now = at(27, hour, minute)
        ttl = cache_ttl_seconds(d(27), now)
        assert now + dt.timedelta(seconds=ttl) <= at(28, 0), f"{hour}:{minute:02d} atravessa a meia-noite"


def test_hoje_as_22h_em_sao_paulo_ainda_e_hoje():
    # 22h em SP já é dia 28 em UTC. Com a data UTC, o dia 27 viraria "ontem" (3 h,
    # ainda incompleto). Aqui `now` está no fuso local, então continua sendo hoje.
    assert cache_ttl_seconds(d(27), at(27, 22)) == HOUR


def test_ttl_nunca_e_zero_ou_negativo():
    # O Redis recusa TTL <= 0 (SETEX com 0 dá erro).
    last_instant = at(27, 23, 59, 59, 900000)
    for day in (20, 26, 27, 29):
        assert cache_ttl_seconds(d(day), last_instant) >= 1
    assert cache_ttl_seconds(d(27), last_instant) == 1


def test_futuro_dura_6_horas():
    assert cache_ttl_seconds(d(28), at(27, 8)) == 6 * HOUR   # amanhã
    assert cache_ttl_seconds(d(29), at(27, 8)) == 6 * HOUR


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted((n, f) for n, f in globals().items() if n.startswith("test_")):
        try:
            fn()
            print(f"  ok     {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FALHA  {name}  {exc}")
    print("\nFALHAS:", failures or "nenhuma")
    sys.exit(1 if failures else 0)
