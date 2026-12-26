# Prior art and acknowledgments

The private *slurm* agent skill (2026) was the starting point for sjobs. We thank its authors for showing how an assistant can reuse a researcher’s SSH session, validate a job before submission and bring results back to the workstation. sjobs is an independent implementation that extends this workflow to dedicated machines and explicitly authorized surplus work.

## Explaining why a job is waiting

Princeton University’s [myshare](https://github.com/PrincetonUniversity/myshare) showed how to explain fair-share data in language researchers can use. In sjobs, `explain` starts with the scheduler’s reason for a pending job. When available, it adds account data from Slurm’s [sshare](https://slurm.schedmd.com/sshare.html) and job priority factors from [sprio](https://slurm.schedmd.com/sprio.html). You can [inspect those reports](operations.md#monitoring) without installing myshare or choosing a model.

## Teaching an assistant local rules

The [Princeton Research Computing Agent Kit](https://github.com/PrincetonUniversity/princeton-rc-agent-kit) informed the [sjobs skill](../SKILL.md) by showing how to ground an assistant’s decisions in a site’s current guidance. In sjobs, researchers [review sources and approve limits](policies.md) for each target. Each institution supplies its own rules.
