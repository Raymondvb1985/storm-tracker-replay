# storm-tracker-replay

Replay and test harness for a personal, home-built thunderstorm tracker.

The tracker itself runs on a small home server and watches lightning, radar and satellite cloud tops around one
household. Before any rule in it is changed, the change is replayed against recorded days and scored: how early
was a storm announced, how many alerts were false, how late was the all-clear. This repository holds the engine
(`share/storm_audit/national/replay/engine/`), draft versions of it under test, the replay sandbox and the scoring
code, and the workflow that runs those tests.

## What is here and what is not

- **Code:** public, in this repository.
- **Recorded weather data:** not here. It comes from third-party sources and is not redistributed. The test runs
  read it from a private store; it is encrypted at rest and in transit (`crypto/sealbox.py`).
- **Test results:** uploaded as encrypted artifacts and opened only on the owner's machine.
- **Logs:** show counts and seconds only.

## Not a warning service

This is a hobby project for one household. Nothing here is an official weather warning and it must not be used as
one. In South Africa, severe-weather warnings are issued by the South African Weather Service.

## Running it

The workflows only start by hand (`workflow_dispatch`) and need the owner's secrets, so they cannot be run from a
fork. Pull requests do not start any workflow.
