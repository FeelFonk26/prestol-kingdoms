"""Pinned place coordinates for beta map, without claims about medieval borders.

Coordinates are present-day city locations used as stable geographical markers.
They do not assign a province to a particular historical state or to a player.
Territorial boundaries require separately reviewed polygon data.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class GeographicHub:
    id: str
    name: str
    lat: float
    lon: float


BETA_GEOGRAPHIC_HUBS = (
    GeographicHub("novgorod", "Великий Новгород", 58.521, 31.275),
    GeographicHub("pskov", "Псков", 57.82, 28.34),
    GeographicHub("smolensk", "Смоленск", 54.782, 32.045),
    GeographicHub("polotsk", "Полоцк", 55.485, 28.77),
    GeographicHub("tver", "Тверь", 56.86, 35.9),
    GeographicHub("moscow", "Москва", 55.752, 37.618),
    GeographicHub("vladimir", "Владимир", 56.129, 40.406),
    GeographicHub("ryazan", "Рязань", 54.62, 39.74),
    GeographicHub("chernigov", "Чернигов", 51.498, 31.29),
    GeographicHub("kiev", "Киев", 50.45, 30.523),
)

BETA_GEOGRAPHIC_HUB_IDS = frozenset(hub.id for hub in BETA_GEOGRAPHIC_HUBS)
assert len(BETA_GEOGRAPHIC_HUBS) == len(BETA_GEOGRAPHIC_HUB_IDS)
