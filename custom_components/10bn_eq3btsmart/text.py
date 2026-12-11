from .const import DOMAIN
from .sealed_controls import WeeklySchedule, DAYS


async def async_setup_entry(hass, config_entry, async_add_entities):
    radio = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([WeeklySchedule(radio, day) for day in range(len(DAYS))])
