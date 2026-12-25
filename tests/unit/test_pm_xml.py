import pytest

from smo_observability.collection import pm_xml
from conftest import FIX


def test_list_form_values_missing_and_suspect():
    f = pm_xml.parse((FIX / "pm_measTypes_list.xml").read_bytes())
    assert f.vendor == "SyntheticVendor"
    by = {(s.meas_obj.rsplit("=", 1)[-1], s.measurement): s for s in f.samples}
    assert by[("1", "DRB.UEThpDl")].value == 12500.5
    assert by[("1", "DRB.UEThpDl")].granularity_s == 900
    assert by[("1", "DRB.UEThpDl")].managed_element == "SubNetwork=Lab,ManagedElement=DU-1"
    assert by[("2", "DRB.UEThpUl")].value is None          # NIL is missing, not zero
    assert by[("2", "RRU.PrbUsedDl")].suspect is True
    assert by[("1", "RRU.PrbUsedDl")].suspect is False


def test_positional_form_and_iso_duration():
    f = pm_xml.parse((FIX / "pm_measType_positional.xml").read_bytes())
    vals = {s.measurement: s.value for s in f.samples}
    assert vals == {"RRC.ConnEstabAtt": 200.0, "RRC.ConnEstabSucc": 196.0, "RRC.ConnMean": None}
    assert {s.granularity_s for s in f.samples} == {900}


def test_external_entities_refused():
    with pytest.raises(Exception):
        pm_xml.parse((FIX / "pm_xxe.xml").read_bytes())


def test_not_a_measurement_file():
    with pytest.raises(ValueError):
        pm_xml.parse(b"<html/>")


@pytest.mark.parametrize("d,s", [("PT900S", 900), ("PT15M", 900), ("PT1H", 3600), ("PT1H30M", 5400), ("P1D", None), ("", None)])
def test_duration(d, s):
    assert pm_xml.duration_s(d) == s


def test_file_and_stream_name_the_network_function_the_same_way():
    """localDn at the container (MeContext) and measObjLdn with the ManagedElement below it, full or relative: the
    values belong to that ManagedElement, as alarms and streams (managed_element of measObjDn) name it."""
    from smo_observability.collection.pm_xml import _element
    from smo_observability.models.alarm import managed_element
    me = "SubNetwork=DEMO,MeContext=O-DU"
    full = "SubNetwork=DEMO,MeContext=O-DU,ManagedElement=1,GNBDUFunction=1,NRCellDU=1"
    assert _element(me, full) == managed_element(full) == "SubNetwork=DEMO,MeContext=O-DU,ManagedElement=1"
    assert _element(me, "ManagedElement=1,GNBDUFunction=1") == "SubNetwork=DEMO,MeContext=O-DU,ManagedElement=1"
    assert _element("RNC-Gbg-1", "RncFunction=RF-1,UtranCell=Gbg-997") == "RNC-Gbg-1"      # TS 32.435 example
    assert _element("SubNetwork=1,ManagedElement=DU-1", "SubNetwork=1,ManagedElement=DU-1,X=1") == "SubNetwork=1,ManagedElement=DU-1"
    assert _element(me, me) == me
