"""Calendario e sessoes da B3.

O caso de 2026 e checado contra o comunicado oficial da B3
("Calendario de negociacao da B3: confira o funcionamento da bolsa em 2026").
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from b3base.calendars import (
    SESSION_B3_EQUITIES,
    SESSION_B3_FX_FUTURES,
    B3HolidayCalendar,
    B3SessionCalendar,
    b3_holidays,
    easter_sunday,
)

# Datas sem negociacao em 2026, conforme o comunicado oficial da B3.
OFICIAL_2026 = {
    dt.date(2026, 1, 1),    # Confraternizacao Universal
    dt.date(2026, 2, 16),   # Carnaval
    dt.date(2026, 2, 17),   # Carnaval
    dt.date(2026, 4, 3),    # Sexta-feira Santa
    dt.date(2026, 4, 21),   # Tiradentes
    dt.date(2026, 5, 1),    # Dia do Trabalho
    dt.date(2026, 6, 4),    # Corpus Christi
    dt.date(2026, 9, 7),    # Independencia
    dt.date(2026, 10, 12),  # N. Sra. Aparecida
    dt.date(2026, 11, 2),   # Finados
    dt.date(2026, 11, 20),  # Consciencia Negra
    dt.date(2026, 12, 24),  # Vespera de Natal, sem pregao
    dt.date(2026, 12, 25),  # Natal
    dt.date(2026, 12, 31),  # Vespera de Ano Novo, sem pregao
}


class TestEaster:
    @pytest.mark.parametrize(
        ("year", "expected"),
        [
            (2024, dt.date(2024, 3, 31)),
            (2025, dt.date(2025, 4, 20)),
            (2026, dt.date(2026, 4, 5)),
            (2027, dt.date(2027, 3, 28)),
        ],
    )
    def test_known_easters(self, year, expected):
        assert easter_sunday(year) == expected


class TestHolidays:
    def test_2026_matches_official_b3_communique(self):
        assert set(b3_holidays(2026)) == OFICIAL_2026

    def test_2026_excludes_july_9(self):
        # A B3 nao observa mais feriados estaduais de SP desde 2022.
        assert dt.date(2026, 7, 9) not in b3_holidays(2026)

    def test_pre_2022_includes_sao_paulo_holidays(self):
        h2021 = b3_holidays(2021)
        assert dt.date(2021, 1, 25) in h2021   # aniversario de SP
        assert dt.date(2021, 7, 9) in h2021    # Revolucao Constitucionalista

    def test_black_awareness_national_from_2024(self):
        assert dt.date(2023, 11, 20) not in b3_holidays(2023)
        assert dt.date(2024, 11, 20) in b3_holidays(2024)

    def test_weekend_holidays_are_dropped(self):
        # 15/11/2026 cai num domingo: nao entra na lista de feriados.
        assert dt.date(2026, 11, 15) not in b3_holidays(2026)
        assert dt.date(2026, 11, 15).weekday() == 6

    @pytest.mark.parametrize(
        ("closed", "last_session"),
        [
            (dt.date(2022, 12, 30), dt.date(2022, 12, 29)),  # 31/12 no sabado
            (dt.date(2023, 12, 29), dt.date(2023, 12, 28)),  # 31/12 no domingo
            (dt.date(2024, 12, 31), dt.date(2024, 12, 30)),
        ],
    )
    def test_no_session_on_last_business_day_of_the_year(self, closed, last_session):
        cal = B3HolidayCalendar()
        assert not cal.is_trading_day(closed)
        assert cal.previous_trading_day(closed) == last_session
        assert cal.is_trading_day(last_session)

    def test_ash_wednesday_is_partial_not_holiday(self):
        cal = B3HolidayCalendar()
        ash = dt.date(2026, 2, 18)
        assert cal.is_trading_day(ash)
        partial = cal.partial_session(ash)
        assert partial is not None
        assert partial.open == dt.time(13, 0)

    def test_trading_day_count_2026(self):
        cal = B3HolidayCalendar()
        days = cal.trading_days(dt.date(2026, 1, 1), dt.date(2026, 12, 31))
        assert len(days) == 247
        assert all(d.weekday() < 5 for d in days)

    def test_overrides(self):
        luto = dt.date(2026, 3, 10)
        cal = B3HolidayCalendar(extra_holidays={luto: "luto oficial"})
        assert not cal.is_trading_day(luto)
        assert cal.holiday_name(luto) == "luto oficial"

        reopened = B3HolidayCalendar(removed_holidays=[dt.date(2026, 5, 1)])
        assert reopened.is_trading_day(dt.date(2026, 5, 1))

    def test_next_and_previous_trading_day(self):
        cal = B3HolidayCalendar()
        # 24, 25 (feriado) e 26-27 (fim de semana) de dezembro de 2026
        assert cal.next_trading_day(dt.date(2026, 12, 23)) == dt.date(2026, 12, 28)
        assert cal.previous_trading_day(dt.date(2026, 1, 1)) == dt.date(2025, 12, 30)


class TestSessionCalendar:
    @pytest.fixture
    def wdo_cal(self):
        return B3SessionCalendar(SESSION_B3_FX_FUTURES)

    def test_open_during_session(self, wdo_cal):
        # 2026-09-29 e terca; 12:00 BRT = 15:00 UTC
        assert wdo_cal.is_open(pd.Timestamp("2026-09-29 15:00", tz="UTC"))

    def test_closed_before_open(self, wdo_cal):
        # 08:30 BRT = 11:30 UTC, antes das 09:00
        ts = pd.Timestamp("2026-09-29 11:30", tz="UTC")
        assert not wdo_cal.is_open(ts)
        assert wdo_cal.reason_closed(ts) == "antes da abertura"

    def test_closed_after_close(self, wdo_cal):
        # 18:45 BRT = 21:45 UTC, depois das 18:30
        ts = pd.Timestamp("2026-09-29 21:45", tz="UTC")
        assert not wdo_cal.is_open(ts)
        assert wdo_cal.reason_closed(ts) == "apos o fechamento"

    def test_closed_on_holiday(self, wdo_cal):
        ts = pd.Timestamp("2026-05-01 15:00", tz="UTC")
        assert not wdo_cal.is_open(ts)
        assert "feriado" in wdo_cal.reason_closed(ts)

    def test_closed_on_weekend(self, wdo_cal):
        ts = pd.Timestamp("2026-09-26 15:00", tz="UTC")  # sabado
        assert wdo_cal.reason_closed(ts) == "fim de semana"

    def test_naive_timestamp_is_rejected(self, wdo_cal):
        with pytest.raises(ValueError, match="naive"):
            wdo_cal.is_open(pd.Timestamp("2026-09-29 15:00"))

    def test_index_futures_close_earlier_than_fx(self):
        assert SESSION_B3_FX_FUTURES.close == dt.time(18, 30)
        assert SESSION_B3_EQUITIES.close == dt.time(17, 0)

    def test_partial_session_window(self, wdo_cal):
        window = wdo_cal.session_window(dt.date(2026, 2, 18))
        assert window is not None and window.is_partial
        assert window.open_utc.tz_convert("America/Sao_Paulo").hour == 13

    def test_session_window_none_on_holiday(self, wdo_cal):
        assert wdo_cal.session_window(dt.date(2026, 12, 25)) is None

    def test_filter_trading_hours_drops_overnight(self, wdo_cal):
        # 24h de candles horarios num dia util
        idx = pd.date_range("2026-09-29 00:00", periods=24, freq="1h", tz="UTC")
        df = pd.DataFrame(
            {"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0},
            index=idx,
        )
        filtered = wdo_cal.filter_trading_hours(df)
        # 09:00-18:30 BRT = 12:00-21:30 UTC -> candles de 12h a 21h = 10
        assert len(filtered) == 10
        assert filtered.index[0].hour == 12
        assert filtered.index[-1].hour == 21

    def test_session_dates_group_by_local_day(self, wdo_cal):
        idx = pd.DatetimeIndex(
            [
                pd.Timestamp("2026-09-29 12:00", tz="UTC"),  # 09:00 BRT dia 29
                pd.Timestamp("2026-09-29 21:00", tz="UTC"),  # 18:00 BRT dia 29
                pd.Timestamp("2026-09-30 12:00", tz="UTC"),  # 09:00 BRT dia 30
            ]
        )
        dates = wdo_cal.session_dates(idx)
        assert list(dates) == [
            dt.date(2026, 9, 29),
            dt.date(2026, 9, 29),
            dt.date(2026, 9, 30),
        ]

    def test_overnight_gaps(self, wdo_cal):
        idx = pd.DatetimeIndex(
            [
                pd.Timestamp("2026-09-29 12:00", tz="UTC"),
                pd.Timestamp("2026-09-29 21:00", tz="UTC"),
                pd.Timestamp("2026-09-30 12:00", tz="UTC"),
                pd.Timestamp("2026-09-30 21:00", tz="UTC"),
            ]
        )
        df = pd.DataFrame(
            {
                "open": [5000.0, 5010.0, 5030.0, 5040.0],
                "high": [5015.0, 5015.0, 5045.0, 5045.0],
                "low": [4995.0, 5005.0, 5025.0, 5035.0],
                "close": [5010.0, 5020.0, 5040.0, 5050.0],
                "volume": [1.0] * 4,
            },
            index=idx,
        )
        gaps = wdo_cal.overnight_gaps(df)
        assert len(gaps) == 1
        row = gaps.iloc[0]
        # fechou 5020 no dia 29, abriu 5030 no dia 30 -> gap de +10 pontos
        assert row["prev_close"] == pytest.approx(5020.0)
        assert row["open"] == pytest.approx(5030.0)
        assert row["gap_points"] == pytest.approx(10.0)

    def test_missing_sessions_detects_hole(self, wdo_cal):
        # 30/09/2026 (quarta) ausente de proposito
        idx = pd.DatetimeIndex(
            [
                pd.Timestamp("2026-09-29 12:00", tz="UTC"),
                pd.Timestamp("2026-10-01 12:00", tz="UTC"),
            ]
        )
        missing = wdo_cal.missing_sessions(
            idx, dt.date(2026, 9, 29), dt.date(2026, 10, 1)
        )
        assert missing == [dt.date(2026, 9, 30)]
