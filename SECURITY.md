# Security policy

Report vulnerabilities privately through GitHub's **Report a vulnerability** feature for this repository. Do not post credentials, ARC configuration dumps, serial numbers, or unredacted diagnostics in public issues.

The integration connects only to the configured local ARC using CGI HTTP digest authentication and DHIP TCP. These protocols are device-provided and are not encrypted. Use a trusted, segmented local network; do not expose the ARC ports to the Internet.

Arm control is off by default. When enabled, Home Assistant can arm and disarm the ARC, so set a code, and treat access to Home Assistant as access to the alarm.

The ARC requires its account password in every arm and disarm command. It is only base64-encoded, not encrypted, so anyone who can capture that traffic or impersonate the ARC can recover it. Use a dedicated ARC account for Home Assistant, with a password you use nowhere else.

Version 1.3.x is the supported public release line. Security fixes will be published as patch releases when feasible.
