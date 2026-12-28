/**
 * Made-up accounts for the sample API: any address signs in with one password.
 */

import { z } from 'zod';

/** What the sample accounts read of a request. */
const BodySchema = z.record(z.string(), z.unknown());

/** The password every sample account has. */
export const SAMPLE_PASSWORD = 'sample-password';

/** What the sample accounts start with. */
export interface SampleAccountOptions {
  /** True when the browser already holds a refresh cookie. */
  signedIn?: boolean;
  /** False when nobody may create an account. */
  registrationOpen?: boolean;
  /** False when the API sends no account mail, so its routes do not exist. */
  mail?: boolean;
  /** False when the account belongs to no tenant. */
  tenant?: boolean;
}

/** The identity routes and the tokens they gave out. */
export interface SampleAccounts {
  /** Answers a request to an identity route. */
  answer: (request: Request) => Promise<Response>;
  /** Answers who the account is. */
  identify: (organizations: string[]) => Response;
  /** Tells whether an authorization header carries an account's token. */
  isToken: (authorization: string | null) => boolean;
}

/**
 * Builds a refusal the way the API words one.
 *
 * @param status - The status code.
 * @param message - The sentence.
 * @param errorCode - The code a client branches on.
 * @returns The response.
 */
function refuse(status: number, message: string, errorCode: string): Response {
  return Response.json(
    { success: false, status, message, request_id: 'req_sample', error_code: errorCode },
    { status },
  );
}

/**
 * Builds the identity routes over one browser's session.
 *
 * @param options - What the accounts start with.
 * @returns The routes.
 */
export function createSampleAccounts({
  signedIn = false,
  registrationOpen = true,
  mail = true,
  tenant = true,
}: SampleAccountOptions): SampleAccounts {
  let session = signedIn;

  /**
   * Starts the browser's session.
   *
   * @returns The access token.
   */
  function issue(): Response {
    session = true;
    return Response.json({
      access_token: 'sample-access-token',
      token_type: 'bearer',
      expires_in: 900,
    });
  }

  /**
   * Answers a route that sends mail or spends a mailed link.
   *
   * @param route - The route's path below the identity routes.
   * @param body - The request's body.
   * @returns The answer, or null when the route is another one.
   */
  function answerMail(route: string, body: Record<string, unknown>): Response | null {
    if (route === 'verify-email' || route === 'reset') {
      return Response.json({ detail: 'Sent.' }, { status: 202 });
    }
    if (route !== 'verify-email/confirm' && route !== 'reset/confirm') {
      return null;
    }
    if (body['token'] === 'expired') {
      return refuse(400, 'This link is invalid or has expired.', 'INVALID_LINK');
    }
    session = session && route !== 'reset/confirm';
    return Response.json({ detail: 'Done.' });
  }

  return {
    answer: async (request) => {
      const route = new URL(request.url).pathname.replace('/v1/identity/', '');
      const text = await request.text();
      const body = text === '' ? {} : BodySchema.parse(JSON.parse(text));
      if (route === 'refresh') {
        return session ? issue() : refuse(401, 'Not signed in.', 'NOT_AUTHENTICATED');
      }
      if (route === 'login') {
        return body['password'] === SAMPLE_PASSWORD
          ? issue()
          : refuse(401, 'Invalid email or password.', 'INVALID_CREDENTIALS');
      }
      if (route === 'logout') {
        session = false;
        return new Response(null, { status: 204 });
      }
      if (route === 'register') {
        return registrationOpen
          ? refuse(403, 'Confirm your email first.', 'EMAIL_VERIFICATION_REQUIRED')
          : refuse(403, 'Registration is closed.', 'REGISTRATION_DISABLED');
      }
      return (mail ? answerMail(route, body) : null) ?? refuse(404, 'Not found.', 'NOT_FOUND');
    },
    identify: (organizations) =>
      tenant
        ? Response.json({
            key_id: 'user:usr_sample',
            name: '',
            scopes: ['events:read', 'org:manage'],
            organizations,
          })
        : refuse(
            403,
            'You are signed in, but you do not belong to an active Waxtrail tenant.',
            'FORBIDDEN',
          ),
    isToken: (authorization) => session && authorization === 'Bearer sample-access-token',
  };
}
