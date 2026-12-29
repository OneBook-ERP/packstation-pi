"""With the Job Card basis the station packs only when a job card roll is on its machine."""

from rig import Rig

ROLL = {"name": "ROLL-RUN-1", "batch_no": "R-001", "job_card": "PO-JOB00001"}


def test_packing_is_blocked_until_a_job_card_roll_is_running(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_limits({"needs_job_card": True, "roll": None})
    state = rig.weigh_pack()

    assert state.pack_count == 0
    assert state.message == "No job card is running on this machine - start a roll on the Roll Desk"

    rig.store.save_limits({"needs_job_card": True, "roll": ROLL})
    rig.service.tick()
    state = rig.weigh_pack()
    assert (state.pack_count, state.job_card) == (1, "PO-JOB00001")


def test_a_started_box_can_be_finished(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_limits({"needs_job_card": True, "roll": ROLL})
    rig.weigh_pack()
    rig.store.save_limits({"needs_job_card": True, "roll": None})
    rig.service.tick()

    assert rig.weigh_pack().pack_count == 2


def test_the_item_basis_needs_no_job_card(tmp_path):
    assert Rig(tmp_path).weigh_pack().pack_count == 1
