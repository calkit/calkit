# Plots the long runs' energy over time and their final states
using CairoMakie
using DelimitedFiles

runs = ("low", "high")
mkpath("figures")
# Energy over time
fig = Figure()
ax = Axis(fig[1, 1]; xlabel = "Step", ylabel = "Energy")
for name in runs
    energy = vec(readdlm("data/sims/longrun-$name/energy.csv", ','))
    lines!(ax, energy; label = name)
end
axislegend(ax)
save("figures/energy.pdf", fig)
# Final state
fig = Figure()
ax = Axis(fig[1, 1]; xlabel = "x", ylabel = "u")
for name in runs
    state = readdlm("data/sims/longrun-$name/state.csv", ',')
    lines!(ax, state[:, 1], state[:, 2]; label = name)
end
axislegend(ax)
save("figures/state.pdf", fig)
