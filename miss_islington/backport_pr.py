import asyncio
import os
import random
import re

import gidgethub.routing
from kombu import exceptions as kombu_ex
from redis import exceptions as redis_ex

from . import tasks, util

EASTER_EGG = "I'm not a witch! I'm not a witch!"
BACKPORT_LABEL_RE = re.compile(r"needs backport to (\d+\.\d+)")

router = gidgethub.routing.Router()


@router.register("pull_request", action="closed")
@router.register("pull_request", action="labeled")
async def backport_pr(event, gh, *args, **kwargs):
    if event.data["pull_request"]["merged"]:

        issue_number = event.data["pull_request"]["number"]
        merged_by = event.data["pull_request"]["merged_by"]["login"]
        created_by = event.data["pull_request"]["user"]["login"]

        commit_hash = event.data["pull_request"]["merge_commit_sha"]

        pr_labels = []
        if event.data["action"] == "labeled":
            pr_labels = [event.data["label"]]
        else:
            gh_issue = await gh.getitem(
                event.data["repository"]["issues_url"],
                {"number": f"{event.data['pull_request']['number']}"},
            )
            pr_labels = await gh.getitem(gh_issue["labels_url"])

        # Only "needs backport to X.Y" names a branch. Bedevere expands the
        # "needs backport to bugfix branches" and "needs backport to all
        # branches" meta labels into those, so they're skipped here.
        branches = [
            match[1]
            for label in pr_labels
            if (match := BACKPORT_LABEL_RE.fullmatch(label["name"]))
        ]
        installation_id = event.data["installation"]["id"]
        if branches:
            easter_egg = ""
            if random.random() < 0.1:
                easter_egg = EASTER_EGG
            thanks_to = ""
            if created_by == merged_by or merged_by == "miss-islington":
                thanks_to = f"Thanks @{created_by} for the PR 🌮🎉."
            else:
                thanks_to = f"Thanks @{created_by} for the PR, and @{merged_by} for merging it 🌮🎉."
            message = (
                f"{thanks_to}. I'm working now to backport this PR to: {', '.join(branches)}."
                f"\n🐍🍒⛏🤖 {easter_egg}"
            )

            await util.leave_comment(gh, issue_number, message)

            sorted_branches = sorted(
                branches, reverse=True, key=lambda v: tuple(map(int, v.split(".")))
            )

            for branch in sorted_branches:
                await kickoff_backport_task(
                    gh, commit_hash, branch, issue_number, created_by, merged_by, installation_id=installation_id
                )


async def kickoff_backport_task(
    gh, commit_hash, branch, issue_number, created_by, merged_by, installation_id
):
    try:
        tasks.backport_task.delay(
            commit_hash,
            branch,
            issue_number=issue_number,
            created_by=created_by,
            merged_by=merged_by,
            installation_id=installation_id
        )
    except (redis_ex.ConnectionError, kombu_ex.OperationalError) as ex:
        err_message = f"I'm having trouble backporting to `{branch}`. Reason: '`{ex}`'. Please retry by removing and re-adding the `needs backport to {branch}` label."
        await util.leave_comment(gh, issue_number, err_message)
