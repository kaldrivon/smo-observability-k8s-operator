"""Drafting snmp.mapping from MIB files (synthetic MIBs under the example enterprise arc 99999)."""
from datetime import datetime, timezone
from pathlib import Path

import yaml

from smo_observability.adapters.snmp.mapping import SNMP_TRAP_OID, interpret
from smo_observability.adapters.snmp.mib import classify, draft_yaml, parse, strip
from smo_observability.configuration.settings import SnmpMapping
from smo_observability.main import cli

MIBS = Path(__file__).resolve().parent.parent / "fixtures" / "mibs"
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)
ALARM = "1.3.6.1.4.1.99999.10.4"


def texts(*names):
    return [(MIBS / n).read_text() for n in names]


def test_comments_and_strings_do_not_confuse_the_parser():
    assert strip('a "x -- y { z }" b -- c\nd -- e -- f') == 'a "" b \nd  f'


def test_oids_resolve_across_modules():
    mib = parse(texts("EXAMPLE-ALARM-MIB", "EXAMPLE-TOP-MIB"))
    assert mib.get("exampleAlarmMajor").oid == ALARM + ".2.0.2"
    assert mib.get("exampleAlarmActiveSeverity").oid == ALARM + ".1.5.1.4"
    assert mib.get("exampleAlarmActiveSeverity").syntax == "ItuPerceivedSeverity"
    assert mib.get("exampleAlarmCritical").objects[0] == "exampleAlarmActiveAlarmId"
    assert not [u for u in mib.unresolved if mib.defs[u].macro != "MODULE-IDENTITY"]


def test_missing_module_is_reported_not_guessed():
    mib = parse(texts("EXAMPLE-ALARM-MIB"))              # without EXAMPLE-TOP-MIB
    assert mib.get("exampleAlarmMajor").oid is None
    assert "OID not resolved" in draft_yaml(texts("EXAMPLE-ALARM-MIB"))


def test_smiv1_trap_type_gets_its_snmpv2_oid():
    mib = parse(texts("EXAMPLE-V1-TRAPS-MIB"))
    assert mib.get("exampleV1FaultRaised").oid == "1.3.6.1.4.1.99999.20.0.1"        # RFC 3584 3.1
    assert mib.get("exampleV1FaultRaised").objects == ["exampleV1Source", "exampleV1Severity"]


def test_notification_names_classified():
    assert classify("exampleAlarmCleared") == ("clear", None)
    assert classify("alarmClearState") == ("clear", None)
    assert classify("exampleAlarmMajor") == ("raise", "MAJOR")
    assert classify("exampleAlarmHeartBeat") == ("heartbeat", None)
    assert classify("alarmActiveState") == ("raise", None)
    assert classify("exampleAlarmListRebuilt")[0] == "other"
    assert classify("linkDown")[0] == "other"


def test_draft_is_a_valid_mapping_that_works():
    draft = yaml.safe_load(draft_yaml(texts("EXAMPLE-ALARM-MIB", "EXAMPLE-TOP-MIB")))
    m = SnmpMapping.model_validate(draft)
    assert m.raise_notifications == [] and m.clear_notifications == [ALARM + ".2.0.5"]
    assert m.severity_by_notification == {ALARM + ".2.0.1": "CRITICAL", ALARM + ".2.0.2": "MAJOR"}
    assert m.fields.alarm_id == ALARM + ".1.5.1.2" and m.fields.event_time == ALARM + ".1.5.1.7"
    up = interpret([(SNMP_TRAP_OID, ALARM + ".2.0.2"), (ALARM + ".1.5.1.2.7", b"A-7"),
                    (ALARM + ".1.5.1.3.7", b"SubNetwork=1,ME=x")], m, NOW)
    down = interpret([(SNMP_TRAP_OID, ALARM + ".2.0.5"), (ALARM + ".1.5.1.2.7", b"A-7")], m, NOW)
    assert up.kind == "raise" and up.body["perceivedSeverity"] == "MAJOR" and down.kind == "clear"
    assert up.body["alarmId"] == down.body["alarmId"] == "A-7"


def test_rfc3877_draft_matches_the_built_in_default():
    draft = yaml.safe_load(draft_yaml([ALARM_MIB_EXCERPT]))
    assert draft["raise_notifications"] == ["1.3.6.1.2.1.118.0.2"]
    assert draft["clear_notifications"] == ["1.3.6.1.2.1.118.0.3"]
    assert draft["fields"]["managed_object"] == "1.3.6.1.2.1.118.1.2.2.1.10"


def test_severity_labels_become_severity_values():
    draft = yaml.safe_load(draft_yaml(texts("EXAMPLE-V1-TRAPS-MIB")))
    assert draft["severity_values"] == {"1": "CRITICAL", "5": "CLEARED"}
    SnmpMapping.model_validate(draft)


def test_cli(capsys, tmp_path):
    assert cli(["snmp-draft-mapping", str(MIBS / "EXAMPLE-ALARM-MIB"), str(MIBS / "EXAMPLE-TOP-MIB")]) == 0
    out = capsys.readouterr().out
    assert "EXAMPLE-ALARM-MIB::exampleAlarmCleared" in out and out.startswith("# Draft snmp.mapping")


# The RFC 3877 notification and table definitions needed for the draft (IETF ALARM-MIB, mib-2 118), shortened.
ALARM_MIB_EXCERPT = """
ALARM-MIB DEFINITIONS ::= BEGIN
IMPORTS MODULE-IDENTITY, OBJECT-TYPE, NOTIFICATION-TYPE, mib-2 FROM SNMPv2-SMI;
alarmMIB MODULE-IDENTITY LAST-UPDATED "200409090000Z" ORGANIZATION "IETF" CONTACT-INFO "" DESCRIPTION "" ::= { mib-2 118 }
alarmObjects OBJECT IDENTIFIER ::= { alarmMIB 1 }
alarmNotifications OBJECT IDENTIFIER ::= { alarmMIB 0 }
alarmActive  OBJECT IDENTIFIER ::= { alarmObjects 2 }
alarmActiveTable OBJECT-TYPE SYNTAX SEQUENCE OF AlarmActiveEntry MAX-ACCESS not-accessible STATUS current
  DESCRIPTION "" ::= { alarmActive 2 }
alarmActiveEntry OBJECT-TYPE SYNTAX AlarmActiveEntry MAX-ACCESS not-accessible STATUS current DESCRIPTION ""
  ::= { alarmActiveTable 1 }
alarmActiveResourceId OBJECT-TYPE SYNTAX ResourceId MAX-ACCESS read-only STATUS current DESCRIPTION ""
  ::= { alarmActiveEntry 10 }
alarmActiveModelPointer OBJECT-TYPE SYNTAX RowPointer MAX-ACCESS read-only STATUS current DESCRIPTION ""
  ::= { alarmActiveEntry 13 }
alarmActiveState NOTIFICATION-TYPE OBJECTS { alarmActiveModelPointer, alarmActiveResourceId } STATUS current
  DESCRIPTION "" ::= { alarmNotifications 2 }
alarmClearState NOTIFICATION-TYPE OBJECTS { alarmActiveModelPointer, alarmActiveResourceId } STATUS current
  DESCRIPTION "" ::= { alarmNotifications 3 }
END
"""
