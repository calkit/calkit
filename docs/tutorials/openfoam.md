# OpenFOAM, Docker, and Reviewer 2

## The problem

Have you ever been here before?
You've done a bunch of work to get a simulation to run, created some figures,
and submitted a paper to a journal.
A month or two later you get the reviews back and you're asked by the dreaded
_Reviewer 2_ to make some minor modifications to a figure.
There's one small problem, however:
You don't remember how that figure was created,
or you've upgraded your laptop and now the script won't run.
Maybe you were able to clone the correct Git repo with the code,
but you don't remember where the data is supposed to be stored.
In other words, your project is not reproducible.

Here we'll show how to fix that.

## Creating and cloning the project repo

Head over to [calkit.io](https://calkit.io)
and log in with your GitHub account.
Click the button to create a new project.
Let's title ours "RANS boundary layer validation",
since for our example, we're going to create a project that attempts to
answer the question:

> What RANS model works best for a simple boundary layer?

We'll keep this private for now
(though in general it's good to work openly.)
Note that creating a project on Calkit also creates the project
Git repo on GitHub.

![Creating a new Calkit project.](img/openfoam/create-project.png)

<!-- TODO: needs human review -->

To use the hub from the command line,
log in once on this machine with:

```sh
calkit hub login
```

Next, clone the repo to your local machine with (filling in your username):

```sh
calkit clone YOUR_USERNAME/rans-boundary-layer-validation
```

Note you can modify the URL above to use SSH if that's how you interact with
GitHub.

![Cloning the repo.](img/openfoam/clone.png)

`calkit clone` is a simple wrapper around `git clone` that sets up the
necessary configuration to use the Calkit hub as a DVC remote,
the place where we're going to push our data,
while our code goes to GitHub.

<!-- TODO: needs human review -->

<!-- prettier-ignore -->
!!! tip

    You can also create the project from the command line,
    which creates it on calkit.io and GitHub
    and sets up the local copy in one step,
    so there's nothing to clone:

    ```sh
    calkit new project rans-boundary-layer-validation \
        --title "RANS boundary layer validation" \
        --hub
    ```

## Getting some validation data

We want to validate these RANS models, so we'll need some data for comparison.
It just so happens that there is already a boundary layer
direct numerical simulation (DNS) dataset on
Calkit downloaded from the
[Johns Hopkins Turbulence Databases (JHTDB)](https://turbulence.pha.jhu.edu/),
so we can simply import that with (after `cd`ing into the project directory):

```sh
calkit import dataset \
    petebachant/boundary-layer-turbulence-modeling/data/jhtdb-transitional-bl/time-ave-profiles.h5 \
    data/jhtdb-profiles.h5
```

If we run `calkit status` we can see that there is one commit that has been
made but not pushed to `origin/main` (on GitHub), so we can
make sure everything is backed up there with `calkit push`.

![Status after importing dataset](img/openfoam/status-after-import-dataset.png)

`calkit status` and `calkit push` behave very similarly to `git status`
and `git push`. In fact, those commands are run alongside some additional
DVC commands, the importance of which we will see shortly.

We can now see our imported dataset as part of the project datasets on the
Calkit website.
We can also see the file is present, but ignored by Git,
since it's managed by DVC.
Because the dataset was imported, it does not take up any of this project's
storage space, but will be present when the repo is cloned.

![Calkit project datasets page.](img/openfoam/datasets-page.png)

## Creating a reproducible OpenFOAM environment with Docker

If you've never worked with Docker,
it can sound a bit daunting,
but Calkit has some tooling to make it a bit easier.
Basically, Docker is going to let us create isolated reproducible
environments in which to run commands and will keep track of
which environments belong to this project in the `calkit.yaml` file.

Let's create an OpenFOAM-based Docker environment with:

```sh
calkit new docker-env \
    --name foam \
    --image openfoam-2406-foampy \
    --from microfluidica/openfoam:2406 \
    --add-layer miniforge \
    --add-layer foampy \
    --description "OpenFOAM v2406 with foamPy."
```

This command will create the necessary Dockerfile and
add the environment to our project metadata.
The environment will be automatically created or updated
as necessary when a command is executed in this environment.

If we run `calkit xenv -- blockMesh -help`,
the Docker image build be built and we'll see the help output from
`blockMesh`.
Running this command again will not kick off a rebuild
unless the Dockerfile is modified.

You'll notice there is a new `.calkit/env-locks` folder
in the repo,
which is how Calkit determines if the image needs to be rebuilt.
We should now
commit and push this file to the hub so it is backed up and accessible to our
collaborators.
We can do this with the `calkit save` command:

```sh
calkit save .calkit/env-locks -m "Add Docker lock file"
```

which does the `add`, `commit`, `push` steps all in one,
deciding which files to store in DVC versus Git, and pushing to the respective
locations to save time and cognitive overhead.
However, if desired, you can of course run those individually for full control.

Now we're good to go.
We didn't need to install OpenFOAM, and neither will our
collaborators.
We're now ready to start setting up the cases.

## Adding the simulation runs to the pipeline

We can run things interactively and make sure things work,
but it's not a good idea to rely on interactive or ad hoc processes
to produce a permanent artifact.
Any time you get to a point where you do want to save something permanent,
the pipeline should be updated to produce that artifact,
so let's add some simulation runs to ours.

We want to run the simulation to validate a few different turbulence models:

- Laminar (no turbulence model)
- $k$–$\epsilon$
- $k$–$\omega$

I've setup this project to use [foamPy](https://github.com/petebachant/foamPy)
to create and run variants of a case with a "templatized"
`turbulenceProperties` file via a script `run.py`,
which we're going to run in our Docker environment.

To simulate the same case for multiple turbulence models,
we're going to create a stage to run our
script, iterating over a sequence of values.
We can create this stage with:

```sh
calkit new python-script-stage \
    --name run-sim \
    --script-path run.py \
    --environment foam \
    --arg "--turbulence-model={turb_model}" \
    --arg "--overwrite" \
    --input system \
    --input constant/transportProperties \
    --output "cases/{turb_model}/postProcessing" \
    --iter turb_model laminar,k-epsilon,k-omega
```

Another call to `calkit status` shows our pipeline needs to be run,
which makes sense, so let's give it another `calkit run`.
You'll note at the very start our Docker image is not rebuilt,
since Calkit checks the environment before running the pipeline
and it hasn't changed.

The output of `calkit status` now shows something we haven't seen yet:
we have some new data produced as part of those simulation runs.
We can do another `calkit save` to ensure everything is committed and
pushed:

```sh
calkit save -am "Run simulations"
```

In this case, the outputs of the simulations were pushed up to the DVC remote
on the hub.

We are defining an output for each simulation as the `postProcessing` folder,
which we will cache and push to the hub for backup,
so others (including our future self),
can pull down the results and work with them without needing to rerun
the simulations.
We are also defining dependencies for the simulations.
What this means is that if anything in the `system` folder, the `run.py`
script, `constant/transportProperties`, or our Dockerfile changes,
DVC will know it needs to rerun the simulations.
Conversely, if those haven't changed and we already have results cached,
there's no need to rerun.
This is nice because to produce our outputs we basically
only need to remember one command and keep running it,
and that's simply `calkit run`,
which is a wrapper around `dvc repro` that parses some additional
metadata to define certain special objects, e.g., datasets or figures.

## Creating a figure to visualize our results

We want to compare the OpenFOAM results to the DNS data,
for which we can plot the mean streamwise velocity profiles, for example.

<!-- TODO: needs human review -->

We can create a pipeline stage to run our plotting script with:

```sh
calkit new python-script-stage \
    --name plot-mean-velocity-profiles \
    --script-path scripts/plot-mean-velocity-profiles.py \
    --environment foam \
    --input data/jhtdb-profiles.h5 \
    --output figures/mean-velocity-profiles.png
```

<!-- TODO: needs human review -->

The figure also depends on the simulation results,
so in `calkit.yaml` we add the outputs of our `run-sim` stage
as inputs to this one,
saving us the trouble of typing out all of those directories manually:

```yaml
plot-mean-velocity-profiles:
  kind: python-script
  script_path: scripts/plot-mean-velocity-profiles.py
  environment: foam
  inputs:
    - data/jhtdb-profiles.h5
    - from_stage_outputs: run-sim
  outputs:
    - figures/mean-velocity-profiles.png
```

<!-- TODO: needs human review -->

Then we declare the figure and the stage that produces it with:

```sh
calkit new figure \
    figures/mean-velocity-profiles.png \
    --title "Mean velocity profiles" \
    --description "Mean velocity profiles from DNS and RANS models." \
    --stage plot-mean-velocity-profiles
```

<!-- TODO: needs human review -->

Alternatively, `calkit xr scripts/plot-mean-velocity-profiles.py -e foam`
runs the script and creates the stage for us,
detecting the inputs and outputs it can,
though paths built up in a loop, like our simulation results,
may need to be added by hand.

Another call to `calkit status` shows we need to run the pipeline again,
and another call to `calkit run` then
`calkit save -m "Run pipeline to create figure"`
will create this figure and push it to the repo.
This figure is now viewable as its own object up on the website:

![Figure on website.](img/openfoam/figure-on-website.png)

## Solving the problem

Now let's show the value of making our project reproducible,
addressing the problem we laid out in the introduction, assuming Reviewer 2's
request was something like:

> The legend labels should be updated to use mathematical symbols.

We're going to pretend we were forced to start from scratch,
so let's delete the local copy of our project repo
and clone it again using same `calkit clone` command we ran above.

![Recloning the repo.](img/openfoam/reclone.png)

After moving into the freshly cloned repo,
you'll notice our imported dataset,
the `cases/*/postProcessing` directories,
and our figure PNG file were all downloaded,
which would not have happened with a simple `git clone`,
since those files are kept out of Git.

Running `calkit status` and `calkit run` again shows that what we've
cloned is fully up-to-date.

Next we edit our plotting script to make the relevant changes.
Then we execute `calkit run`.
Again, notice how the simulations were not rerun thanks to the DVC cache.

If we run `calkit status` we see there are some differences,
so we run `calkit save -am "Change x-axis label for reviewer 2"`
to get those saved and backed up.
If we go visit the project on the Calkit website, we see our figure is
up-to-date and has the requested changes in the legend.
Reviewer 2 will be so happy 😀

![Updated figure on website.](img/openfoam/figure-on-website-updated.png)

## Conclusions and next steps

We created a project that runs OpenFOAM simulations reproducibly,
produces a figure comparing against an imported dataset,
and ensures these are kept in version control
and backed up to the hub.
This is of course a simplified example for demonstration,
but you could imagine expanding the pipeline
to include more operations, such as:

- Running a mesh independence study.
- Building a LaTeX document as a report or paper.

Since DVC pipelines can run any arbitrary command,
you're not locked into a specific language or framework.
You could run shell scripts, MATLAB programs, etc.,
all in a single pipeline.

See this project up on
[Calkit](https://calkit.io/petebachant/rans-boundary-layer-validation)
and [GitHub](https://github.com/petebachant/rans-boundary-layer-validation).
