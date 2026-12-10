# Troubleshooting Guides

## Login problems
Tiers: free, pro, enterprise
If you cannot sign in, check that you are using the email address on the account, then choose "Forgot password" on the sign-in page to get a password reset link by email. Reset links expire after 30 minutes. Enterprise users on SSO must sign in through their identity provider; password resets do not apply to them. If the page stays blank or white, try refreshing it or using a different browser.

## Sync is delayed
Tiers: free, pro, enterprise
Project sync normally completes within 2 minutes. Refresh the page and check the status page. If sync is delayed more than 30 minutes, ask for a person and give the project name and the approximate time of the last successful sync.

## API rate limit errors
Tiers: pro, enterprise
Pro accounts are limited to 600 API requests per minute and Enterprise to 3000. A 429 response means the limit was hit; clients should retry with exponential backoff. If 429s keep happening below the limit, ask for a person.

## Billing page not loading
Tiers: pro, enterprise
Clear your browser cache or try a private window. Only workspace owners and billing admins can view the billing page. If you have the correct role and the page still fails, ask for a person.
