# The domain's zone, records and mappings were first created with gcloud
# (2026-12-19). These blocks adopt them into state; they are no-ops once imported
# and can be deleted after the first successful apply.

import {
  to = module.domain[0].google_dns_managed_zone.this
  id = "projects/presto-516720/managedZones/posteralchemy"
}

import {
  for_each = { "@" = "posteralchemy.ai", "www" = "www.posteralchemy.ai" }
  to       = module.domain[0].google_cloud_run_domain_mapping.this[each.key]
  id       = "locations/us-central1/namespaces/presto-516720/domainmappings/${each.value}"
}

import {
  for_each = { "@ A" = "posteralchemy.ai./A", "@ AAAA" = "posteralchemy.ai./AAAA", "www CNAME" = "www.posteralchemy.ai./CNAME" }
  to       = module.domain[0].google_dns_record_set.mapping[each.key]
  id       = "projects/presto-516720/managedZones/posteralchemy/rrsets/${each.value}"
}

import {
  to = module.domain[0].google_dns_record_set.txt[0]
  id = "projects/presto-516720/managedZones/posteralchemy/rrsets/posteralchemy.ai./TXT"
}

import {
  to = module.domain[0].google_dns_record_set.extra["@ MX"]
  id = "projects/presto-516720/managedZones/posteralchemy/rrsets/posteralchemy.ai./MX"
}

import {
  for_each = {
    "resend._domainkey TXT" = "resend._domainkey.posteralchemy.ai./TXT"
    "send CNAME"            = "send.posteralchemy.ai./CNAME"
    "rsend CNAME"           = "rsend.posteralchemy.ai./CNAME"
    "_dmarc TXT"            = "_dmarc.posteralchemy.ai./TXT"
  }
  to = module.domain[0].google_dns_record_set.extra[each.key]
  id = "projects/presto-516720/managedZones/posteralchemy/rrsets/${each.value}"
}
