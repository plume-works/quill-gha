const { describe, expect, test } = require('bun:test');
const { REVIEWER_LOGIN, STAND_IN_PREFIX } = require('./review-gate.js');
const {
  describePullRequest,
  authorizeActor,
  preparePrompt,
  checkTrustedBot,
  approveTrustedBot,
} = require('./review-steps.js');

const BOT = 'acme-bot[bot]';
const SHA = 'a'.repeat(40);
const repo = { owner: 'acme', repo: 'app' };

/** A `core` that records the outputs and the notices. */
function fakeCore() {
  const outputs = {};
  const notices = [];
  return {
    outputs,
    notices,
    info: () => {},
    notice: (message) => notices.push(message),
    setOutput: (name, value) => {
      outputs[name] = value;
    },
  };
}

/** A `github` whose list endpoints return pages, read as octokit's paginate reads them. */
function fakeGithub(pages, { get, permission } = {}) {
  const reads = [];
  const parameters = {};
  const endpoint = (name) => Object.assign(() => {}, { endpointName: name });
  return {
    reads,
    parameters,
    paginate: async ({ endpointName }, requested, map = (response) => response.data) => {
      parameters[endpointName] = requested;
      const items = [];
      let stopped = false;
      for (const data of pages[endpointName] ?? []) {
        reads.push(endpointName);
        items.push(...map({ data }, () => (stopped = true)));
        if (stopped) {
          break;
        }
      }
      return items;
    },
    rest: {
      issues: { listLabelsOnIssue: endpoint('labels') },
      repos: { listActivities: endpoint('activities'), getCollaboratorPermissionLevel: permission },
      pulls: {
        listCommits: endpoint('commits'),
        listReviews: endpoint('reviews'),
        get: async (requested) => {
          parameters.get = requested;
          reads.push('get');
          return { data: get };
        },
      },
    },
  };
}

describe('describePullRequest', () => {
  const describeHead = async (fullName, { draft = false, labels = [] } = {}) => {
    const core = fakeCore();
    const pull_request = { number: 7, draft, head: { sha: SHA, ref: 'topic', repo: { full_name: fullName } } };
    const github = fakeGithub({ labels: [labels.map((name) => ({ name }))] });
    await describePullRequest({ github, core, context: { repo, payload: { pull_request } } });
    return core.outputs;
  };

  test('a head in the repository is checked out at its immutable commit', async () => {
    expect(await describeHead('acme/app', { draft: true })).toEqual({
      ref: SHA,
      prNumber: 7,
      headRef: 'topic',
      isFork: false,
      isPullRequest: true,
      isDraft: true,
      blockAiReviews: false,
      requestLabel: false,
    });
  });

  test('a fork head sets nothing to check out', async () => {
    const outputs = await describeHead('other/app');
    expect(outputs.isFork).toBe(true);
    expect(outputs).not.toContainAnyKeys(['ref', 'prNumber', 'headRef']);
  });

  test.each([
    ['request-ai-review', { requestLabel: true, blockAiReviews: false }],
    ['block-ai-reviews', { requestLabel: false, blockAiReviews: true }],
    ['other', { requestLabel: false, blockAiReviews: false }],
  ])('the live label %s sets its output', async (name, expected) => {
    expect(await describeHead('acme/app', { labels: [name] })).toMatchObject(expected);
  });
});

describe('authorizeActor', () => {
  const authorize = (permission) =>
    authorizeActor({ github: fakeGithub({}, { permission }), context: { repo, actor: 'dev' } });

  test('an actor with write access passes', async () => {
    await authorize(async ({ username }) => ({ data: { permission: username === 'dev' ? 'write' : 'none' } }));
  });

  test('an actor without write access is refused', async () => {
    await expect(authorize(async () => ({ data: { permission: 'read' } }))).rejects.toThrow(
      'User dev does not have permission',
    );
  });

  test('a failed lookup is refused', async () => {
    const failed = authorize(async () => {
      throw new Error('HTTP 500');
    });
    await expect(failed).rejects.toThrow('Could not verify write access for dev: HTTP 500');
  });
});

describe('preparePrompt', () => {
  const prepare = (payload, facts) => {
    const core = fakeCore();
    preparePrompt({ core, context: { eventName: 'pull_request', repo, payload }, prNumber: '7', facts });
    return core.outputs;
  };

  test.each([
    ['a requested review', { action: 'labeled', label: { name: 'request-ai-review' } }, { requestLabel: true }, true],
    ['another label', { action: 'labeled', label: { name: 'other' } }, { requestLabel: true }, false],
    ['a push after a review', { action: 'synchronize' }, { reviewExists: true }, false],
    ['a draft', { action: 'opened' }, { isDraft: true }, false],
  ])('the event and the facts decide the review: %s', (_, payload, facts, expected) => {
    expect(prepare(payload, facts).wantsReview).toBe(expected);
  });

  test('the prompt names the pull request and the review skill', () => {
    const { claudePrompt } = prepare({ action: 'opened' }, {});
    expect(claudePrompt).toContain('REPOSITORY: acme/app\n');
    expect(claudePrompt).toContain('ISSUE OR PR NUMBER: 7\n');
    expect(claudePrompt).toContain('skill: "agentdev:pr-review"');
  });
});

describe('checkTrustedBot', () => {
  test.each([
    [BOT, { approve: 'true' }],
    ['other[bot]', {}],
  ])('%s sets %p', (login, expected) => {
    const core = fakeCore();
    checkTrustedBot({ core, context: { payload: { pull_request: { user: { login } } } }, trustedBots: BOT });
    expect(core.outputs).toEqual(expected);
  });
});

describe('approveTrustedBot', () => {
  const activity = (activity_type, login = BOT) => ({ activity_type, actor: { login }, after: SHA });
  const ownCommit = {
    sha: SHA,
    author: { login: BOT },
    committer: { login: BOT },
    commit: { verification: { verified: true } },
  };
  const review = (id, body) => ({ id, body, state: 'APPROVED', user: { login: REVIEWER_LOGIN } });
  const standIn = review(1, `${STAND_IN_PREFIX} trusted bot.`);

  const run = async ({ activities = [[activity('branch_creation')]], reviews = [], labels = [] } = {}) => {
    const core = fakeCore();
    const calls = [];
    const record = (name) => async (parameters) => calls.push([name, parameters]);
    const github = fakeGithub(
      { activities, commits: [[ownCommit]], reviews: [reviews] },
      { get: { labels: labels.map((name) => ({ name })) } },
    );
    await approveTrustedBot({
      github,
      core,
      app: { rest: { pulls: { dismissReview: record('dismiss'), createReview: record('create') } } },
      context: { repo, payload: { pull_request: { number: 7, user: { login: BOT }, head: { ref: 'topic' } } } },
    });
    return { calls, core, reads: github.reads, parameters: github.parameters };
  };

  test("the bot's own commits are approved with a body that marks the approval", async () => {
    const { calls } = await run();
    expect(calls).toEqual([
      ['create', { ...repo, pull_number: 7, event: 'APPROVE', body: expect.stringContaining(BOT) }],
    ]);
    // The next run must recognize this approval as its own.
    const { calls: next } = await run({ reviews: [review(1, calls[0][1].body)] });
    expect(next).toEqual([]);
  });

  test('a foreign push withdraws the approval and leaves the AI review', async () => {
    const { calls, core } = await run({
      activities: [[activity('push', 'dev'), activity('branch_creation')]],
      reviews: [standIn, review(2, 'Looks good.')],
    });
    const reason = `push to ${SHA} by dev`;
    expect(calls).toEqual([
      ['dismiss', { ...repo, pull_number: 7, review_id: 1, message: `Trusted-bot approval withdrawn: ${reason}.` }],
    ]);
    expect(core.notices).toEqual([`Not approving the pull request by ${BOT}: ${reason}.`]);
  });

  test('a live request label holds back the approval', async () => {
    expect((await run({ labels: ['request-ai-review'] })).calls).toEqual([]);
  });

  test('the reads cover only the pull request and its branch, newest push first', async () => {
    const { parameters } = await run();
    const pull = { ...repo, pull_number: 7 };
    expect(parameters).toMatchObject({
      activities: { ...repo, ref: 'refs/heads/topic', direction: 'desc' },
      commits: pull,
      get: pull,
      reviews: pull,
    });
  });

  test('the labels are read before the reviews', async () => {
    const { reads } = await run();
    expect(reads.indexOf('get')).toBeLessThan(reads.indexOf('reviews'));
  });

  test('the push history is read only back to the latest branch creation', async () => {
    const { calls, reads } = await run({
      activities: [[activity('push')], [activity('branch_creation')], [activity('push', 'dev')]],
    });
    expect(reads.filter((name) => name === 'activities')).toHaveLength(2);
    expect(calls.map(([name]) => name)).toEqual(['create']);
  });
});
