"""Research poller target selection."""

from custom_components.dahua_arc.protocol.inventory import RadioDeviceInfo
from custom_components.dahua_arc.protocol.models import Zone
from custom_components.dahua_arc.research.wpan import WPANResearchPoller


def _radio(level1: int, index: int) -> RadioDeviceInfo:
    return RadioDeviceInfo(
        level1=level1,
        alarm_index=index,
        name="d",
        sense_method="",
        classification="contact",
    )


def _poller(zones, radios):
    return WPANResearchPoller("h", 5000, "u", "p", zones, radios)


def test_motion_zones_stay_the_only_targets():
    zones = {
        1: Zone(index=1, level1=1, classification="motion"),
        2: Zone(index=2, level1=2, classification="contact"),
    }
    poller = _poller(zones, {1: _radio(1, 1), 2: _radio(2, 2)})
    assert set(poller.zones) == {1}


def test_wireless_contact_polled_when_no_motion_zone():
    zones = {
        2: Zone(index=2, level1=2, classification="contact"),
        3: Zone(index=3, level1=None, classification="contact"),
    }
    poller = _poller(zones, {2: _radio(2, 2)})
    assert set(poller.zones) == {2}
