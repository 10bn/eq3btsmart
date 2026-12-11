from .const import DOMAIN
from .sealed_controls import AdvertInterval, DescaleSelect


async def async_setup_entry(hass, config_entry, async_add_entities):
    radio = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([DescaleSelect(radio), AdvertInterval(radio)])
