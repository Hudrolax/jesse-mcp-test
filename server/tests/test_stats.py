"""Тесты поправки на число попыток."""

from __future__ import annotations

import math

import pytest

from jesseq import stats


class TestNormPpf:
    @pytest.mark.parametrize(
        "p,expected",
        [(0.5, 0.0), (0.975, 1.959964), (0.025, -1.959964), (0.99, 2.326348), (0.001, -3.090232)],
    )
    def test_known_quantiles(self, p, expected):
        assert stats.norm_ppf(p) == pytest.approx(expected, abs=1e-5)

    def test_round_trip_with_cdf(self):
        for p in (0.01, 0.2, 0.5, 0.8, 0.999):
            assert stats.norm_cdf(stats.norm_ppf(p)) == pytest.approx(p, abs=1e-6)

    def test_out_of_range_rejected(self):
        for bad in (0.0, 1.0, -0.1, 1.5):
            with pytest.raises(ValueError):
                stats.norm_ppf(bad)


class TestExpectedMaxSharpe:
    def test_grows_with_number_of_trials(self):
        """Чем больше перебор, тем выше планка, которую надо превзойти."""
        few = stats.expected_max_sharpe(10, 1.0)
        many = stats.expected_max_sharpe(1000, 1.0)
        assert many > few > 0

    def test_scales_with_dispersion(self):
        assert stats.expected_max_sharpe(100, 2.0) == pytest.approx(
            2 * stats.expected_max_sharpe(100, 1.0), rel=1e-9
        )

    def test_hundred_trials_give_about_two_and_a_half_sigma(self):
        """Ориентир: сто попыток дают максимум около 2.5 стандартных отклонений."""
        assert 2.3 < stats.expected_max_sharpe(100, 1.0) < 2.8

    def test_single_trial_needs_no_correction(self):
        assert stats.expected_max_sharpe(1, 1.0) == 0.0

    def test_zero_dispersion_gives_zero(self):
        assert stats.expected_max_sharpe(100, 0.0) == 0.0


class TestSharpeStandardError:
    def test_shrinks_with_more_observations(self):
        assert stats.sharpe_standard_error(1.0, 1000) < stats.sharpe_standard_error(1.0, 100)

    def test_too_few_observations_gives_nan(self):
        assert math.isnan(stats.sharpe_standard_error(1.0, 1))


class TestDeflatedSharpe:
    def test_strong_result_survives_modest_search(self):
        got = stats.deflated_sharpe(sharpe=2.5, trials=10, observations=500, sharpe_std=0.2)
        assert got["clears_threshold"] is True
        assert "не объясняется" in got["verdict"]

    def test_mediocre_result_fails_after_heavy_search(self):
        """
        Тот же Sharpe, но после тысячи попыток и при большом разбросе —
        обычный максимум из шума.
        """
        got = stats.deflated_sharpe(sharpe=1.2, trials=1000, observations=200, sharpe_std=0.5)
        assert got["clears_threshold"] is False
        assert "даёт и перебор" in got["verdict"]

    def test_no_search_no_correction(self):
        got = stats.deflated_sharpe(sharpe=1.0, trials=1, observations=100)
        assert "поправка не требуется" in got["verdict"]

    def test_falls_back_to_analytic_error_without_dispersion(self):
        got = stats.deflated_sharpe(sharpe=1.5, trials=50, observations=300)
        assert got["sharpe_dispersion_used"] > 0
        assert got["expected_max_from_trials"] > 0

    def test_threshold_rises_with_trials(self):
        low = stats.deflated_sharpe(1.5, trials=5, observations=300, sharpe_std=0.3)
        high = stats.deflated_sharpe(1.5, trials=5000, observations=300, sharpe_std=0.3)
        assert high["expected_max_from_trials"] > low["expected_max_from_trials"]
