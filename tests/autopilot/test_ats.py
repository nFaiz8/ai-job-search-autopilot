import unittest

from autopilot.ats import detect_ats, workday_tenant


class DetectAts(unittest.TestCase):
    def test_known_hosts(self):
        self.assertEqual(detect_ats("https://job-boards.greenhouse.io/atoms/jobs/8869094002"), "greenhouse")
        self.assertEqual(detect_ats("https://boards.greenhouse.io/mill/jobs/1"), "greenhouse")
        self.assertEqual(detect_ats("https://jobs.lever.co/CesiumAstro/abc"), "lever")
        self.assertEqual(detect_ats("https://jobs.ashbyhq.com/etched/904ddf46"), "ashby")
        self.assertEqual(detect_ats("https://jobs.smartrecruiters.com/WesternDigital/7440"), "smartrecruiters")
        self.assertEqual(detect_ats("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/x"), "workday")
        self.assertEqual(detect_ats("https://wd1.myworkdaysite.com/recruiting/imeg/Imeg_Careers/job/x"), "workday")

    def test_lookalikes_fail_closed(self):
        for url in ["https://evil-greenhouse.io/x", "https://job-boards.greenhouse.io.evil.com/x",
                    "https://greenhouse.io@evil.com/x", "https://lever.co.attacker.net/x",
                    "http://jobs.lever.co/x", "not a url", ""]:
            self.assertEqual(detect_ats(url), "other", url)

    def test_company_hosted_gh_embed_is_other(self):
        self.assertEqual(detect_ats("https://www.zipline.com/open-roles/7903711003"), "other")


class WorkdayTenant(unittest.TestCase):
    def test_tenant_from_subdomain_and_path(self):
        self.assertEqual(workday_tenant("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/x"), "nvidia")
        self.assertEqual(workday_tenant("https://wd1.myworkdaysite.com/recruiting/imeg/Imeg_Careers/job/x"), "imeg")
        self.assertIsNone(workday_tenant("https://jobs.lever.co/x"))


class PostingId(unittest.TestCase):
    UUID = "0b4c1f2e-1a2b-4c3d-9e8f-001122334455"

    def same(self, *urls):
        from autopilot.ats import posting_id
        ids = {posting_id(u) for u in urls}
        self.assertEqual(len(ids), 1, ids)
        [pid] = ids
        self.assertIsNotNone(pid)
        self.assertRegex(pid, r"^[A-Za-z0-9._-]+$")
        return pid

    def test_greenhouse_forms_collapse(self):
        pid = self.same("https://job-boards.greenhouse.io/acme/jobs/123",
                        "https://boards.greenhouse.io/acme/jobs/123",
                        "https://boards.greenhouse.io/Acme/jobs/123/?gh_src=simplify#app",
                        "https://boards.greenhouse.io/embed/job_app?for=acme&token=123",
                        "https://job-boards.greenhouse.io/embed/job_app?token=123&for=acme",
                        "https://boards.greenhouse.io/acme?gh_jid=123")
        self.assertEqual(pid, "greenhouse.acme.123")

    def test_lever_forms_collapse(self):
        pid = self.same(f"https://jobs.lever.co/acme/{self.UUID}",
                        f"https://jobs.lever.co/acme/{self.UUID}/apply",
                        f"https://jobs.lever.co/acme/{self.UUID.upper()}/apply?lever-source=Simplify",
                        f"https://jobs.eu.lever.co/acme/{self.UUID}/")
        self.assertEqual(pid, f"lever.acme.{self.UUID}")

    def test_ashby_forms_collapse(self):
        pid = self.same(f"https://jobs.ashbyhq.com/acme/{self.UUID}",
                        f"https://jobs.ashbyhq.com/acme/{self.UUID}/application",
                        f"https://jobs.ashbyhq.com/Acme/{self.UUID.upper()}/application?utm_source=x")
        self.assertEqual(pid, f"ashby.acme.{self.UUID}")

    def test_workday_forms_collapse(self):
        pid = self.same("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/Santa-Clara/HW-Intern_JR1999",
                        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/Santa-Clara/HW-Intern_JR1999",
                        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/Santa-Clara/HW-Intern_JR1999/apply",
                        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/Santa-Clara/HW-Intern_JR1999/apply/applyManually",
                        "https://nvidia.wd1.myworkdayjobs.com/External/job/Remote/Other-Title_JR1999")
        self.assertEqual(pid, "workday.nvidia.jr1999")
        self.same("https://wd1.myworkdaysite.com/recruiting/imeg/Imeg_Careers/job/Chicago/EE-Intern_R123",
                  "https://wd1.myworkdaysite.com/en-US/recruiting/imeg/Imeg_Careers/job/Chicago/EE-Intern_R123/apply")

    def test_smartrecruiters_forms_collapse(self):
        pid = self.same("https://jobs.smartrecruiters.com/WesternDigital/744000012345-hardware-intern",
                        "https://jobs.smartrecruiters.com/westerndigital/744000012345?trid=x",
                        "https://careers.smartrecruiters.com/WesternDigital/744000012345-other-slug")
        self.assertEqual(pid, "smartrecruiters.westerndigital.744000012345")

    def test_different_postings_differ(self):
        from autopilot.ats import posting_id
        self.assertNotEqual(posting_id("https://job-boards.greenhouse.io/acme/jobs/123"),
                            posting_id("https://job-boards.greenhouse.io/acme/jobs/124"))
        self.assertNotEqual(posting_id("https://job-boards.greenhouse.io/acme/jobs/123"),
                            posting_id("https://job-boards.greenhouse.io/other/jobs/123"))
        self.assertNotEqual(posting_id(f"https://jobs.lever.co/acme/{self.UUID}"),
                            posting_id(f"https://jobs.ashbyhq.com/acme/{self.UUID}"))

    def test_unknown_or_odd_urls_are_none(self):
        from autopilot.ats import posting_id
        for url in ["https://jobs.example-ats.com/nvidia/1", "https://www.hrt.com/careers/job/?gh_jid=7899574",
                    "https://job-boards.greenhouse.io/acme", "https://job-boards.greenhouse.io/acme/jobs/abc",
                    "https://jobs.lever.co/acme/not-a-uuid", "https://jobs.ashbyhq.com/acme",
                    "http://jobs.lever.co/acme/" + self.UUID, "https://nvidia.wd5.myworkdayjobs.com/Site",
                    "https://jobs.smartrecruiters.com/oneclick-ui/company/X/publication/abc",
                    "https://job-boards.greenhouse.io/ac%2Fme/jobs/1", "", "not a url", None]:
            self.assertIsNone(posting_id(url), url)


class GreenhouseJob(unittest.TestCase):
    def test_board_and_company_page_share_the_job_key(self):
        from autopilot.ats import greenhouse_job, posting_keys
        for u in ("https://job-boards.greenhouse.io/flyzipline/jobs/8020865003",
                  "https://job-boards.greenhouse.io/embed/job_app?for=flyzipline&token=8020865003",
                  "https://www.zipline.com/open-roles/8020865003?gh_jid=8020865003"):
            self.assertEqual(greenhouse_job(u), "ghjob.8020865003", u)
        self.assertEqual(posting_keys("https://www.zipline.com/open-roles/8020865003?gh_jid=8020865003"),
                         {"ghjob.8020865003"})
        for u in ("https://www.zipline.com/open-roles?gh_jid=abc", "https://jobs.lever.co/acme/x", None, ""):
            self.assertIsNone(greenhouse_job(u), u)
